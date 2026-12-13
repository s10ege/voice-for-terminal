"""Reproducible Turkish speech accuracy benchmark for VoiceBridge.

Evaluates the laptop receiver's own transcription path (`WhisperTranscriber` +
`sanitize_for_paste`) against a fixed, deterministic subset of Google FLEURS
`tr_tr` (`test` split, CC-BY-4.0), computing corpus-level Word Error Rate (WER)
and Character Error Rate (CER) after Turkish-aware text normalization.

Usage:
    python -m voicebridge.bench_accuracy --limit 100 --device cpu \\
        --output laptop/benchmarks/fleurs_tr_tr_summary.json
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import platform
import random
import re
import sys
import tarfile
import time
from typing import Callable, Protocol, Sequence
import unicodedata
from urllib.request import Request, urlopen

from voicebridge.config import VALID_DEVICES, Config
from voicebridge.paste import sanitize_for_paste
from voicebridge.transcribe import WhisperTranscriber


logger = logging.getLogger(__name__)

FLEURS_REPO_ID = "google/fleurs"
FLEURS_CONFIG = "tr_tr"
FLEURS_SPLIT = "test"
FLEURS_REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
FLEURS_LICENSE = "CC-BY-4.0"
FLEURS_BASE_URL = "https://huggingface.co/datasets/google/fleurs/resolve"
FLEURS_SAMPLE_RATE = 16000

DEFAULT_CACHE_DIR = Path.home() / ".cache" / "voicebridge" / "benchmarks" / "fleurs" / FLEURS_CONFIG
DEFAULT_SUBSET_SIZE = 100
DEFAULT_SEED = 42
DEFAULT_SELECTION = "seeded"
VALID_SELECTIONS = ("seeded", "head")

NORMALIZATION_VERSION = "turkish_lower_no_punct_v1"
NORMALIZATION_STEPS = [
    "Unicode NFC normalization",
    "Turkish-aware lowercasing (U+0130 'İ' -> 'i', U+0049 'I' -> 'ı', then .lower(), stripping stray U+0307)",
    "Remove apostrophes (U+0027, U+2019, U+2018, U+02BC) so Turkish proper-noun suffixes remain attached to their stem",
    "Replace remaining Unicode punctuation (P*) and symbols (S*) with spaces",
    "Collapse repeated whitespace and strip leading/trailing spaces",
]

_APOSTROPHES = frozenset({"'", "\u2019", "\u2018", "\u02bc"})
_WHITESPACE_RE = re.compile(r"\s+")
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_DOWNLOAD_TIMEOUT_SECONDS = 60.0


class AudioTranscriber(Protocol):
    """Minimal protocol matching `WhisperTranscriber.transcribe`."""

    def transcribe(self, audio_bytes: bytes) -> str: ...


@dataclass(frozen=True, slots=True)
class UtteranceRecord:
    """Single row parsed from FLEURS `test.tsv`."""

    utterance_id: str
    filename: str
    raw_transcription: str
    num_samples: int
    gender: str = ""

    @property
    def duration_seconds(self) -> float:
        return self.num_samples / float(FLEURS_SAMPLE_RATE)


@dataclass(frozen=True, slots=True)
class AccuracyMetrics:
    """Corpus-level WER/CER and edit counts from jiwer."""

    utterance_count: int
    wer: float
    cer: float
    word_substitutions: int
    word_deletions: int
    word_insertions: int
    word_hits: int
    reference_words: int
    char_substitutions: int
    char_deletions: int
    char_insertions: int
    char_hits: int
    reference_chars: int


@dataclass(frozen=True, slots=True)
class UtteranceResult:
    """Per-utterance timing and normalized error metrics."""

    utterance_id: str
    filename: str
    audio_seconds: float
    elapsed_seconds: float
    wer: float
    cer: float
    reference_words: int
    hypothesis_words: int
    reference_normalized: str | None = None
    hypothesis_normalized: str | None = None


def normalize_turkish_text(text: str) -> str:
    """Normalize text for Turkish ASR evaluation.

    Applies NFC normalization, Turkish-aware casing (`İ` -> `i`, `I` -> `ı`),
    apostrophe removal (preserving Turkish stem+suffix tokens), replacement of
    all other Unicode punctuation/symbols with spaces, and whitespace collapse.
    """
    nfc = unicodedata.normalize("NFC", text)
    lowered = nfc.replace("\u0130", "i").replace("I", "\u0131").lower().replace("\u0307", "")

    chars: list[str] = []
    for ch in lowered:
        if ch in _APOSTROPHES:
            continue
        category = unicodedata.category(ch)
        if category.startswith(("P", "S")):
            chars.append(" ")
        else:
            chars.append(ch)

    return _WHITESPACE_RE.sub(" ", "".join(chars)).strip()


def _import_jiwer():
    try:
        import jiwer
    except ImportError as exc:
        raise RuntimeError(
            "The optional `jiwer` package is required for accuracy scoring. "
            "Install it with: pip install -e 'laptop[bench]'"
        ) from exc
    return jiwer


def compute_error_rates(
    references: Sequence[str],
    hypotheses: Sequence[str],
    *,
    normalizer: Callable[[str], str] = normalize_turkish_text,
) -> AccuracyMetrics:
    """Compute corpus-level WER and CER over aligned reference/hypothesis lists."""
    if len(references) != len(hypotheses):
        raise ValueError(
            f"Reference/hypothesis length mismatch: {len(references)} vs {len(hypotheses)}"
        )
    if not references:
        raise ValueError("At least one reference/hypothesis pair is required")

    norm_refs = [normalizer(ref) for ref in references]
    norm_hyps = [normalizer(hyp) for hyp in hypotheses]

    if not any(norm_refs):
        raise ValueError("Normalized references are all empty; cannot compute WER/CER")

    jiwer = _import_jiwer()
    word_out = jiwer.process_words(norm_refs, norm_hyps)
    char_out = jiwer.process_characters(norm_refs, norm_hyps)

    ref_words = word_out.hits + word_out.substitutions + word_out.deletions
    ref_chars = char_out.hits + char_out.substitutions + char_out.deletions

    return AccuracyMetrics(
        utterance_count=len(norm_refs),
        wer=float(word_out.wer),
        cer=float(char_out.cer),
        word_substitutions=int(word_out.substitutions),
        word_deletions=int(word_out.deletions),
        word_insertions=int(word_out.insertions),
        word_hits=int(word_out.hits),
        reference_words=int(ref_words),
        char_substitutions=int(char_out.substitutions),
        char_deletions=int(char_out.deletions),
        char_insertions=int(char_out.insertions),
        char_hits=int(char_out.hits),
        reference_chars=int(ref_chars),
    )


def parse_fleurs_tsv(tsv_path: Path) -> list[UtteranceRecord]:
    """Parse a FLEURS TSV manifest (`id, filename, raw, norm, chars, num_samples, gender`)."""
    records: list[UtteranceRecord] = []
    with tsv_path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) < 6:
                raise ValueError(
                    f"Malformed FLEURS TSV at {tsv_path}:{line_no} "
                    f"(expected at least 6 tab-separated columns, got {len(parts)})"
                )
            try:
                num_samples = int(parts[5])
            except ValueError as exc:
                raise ValueError(
                    f"Invalid sample count at {tsv_path}:{line_no}: {parts[5]!r}"
                ) from exc
            records.append(
                UtteranceRecord(
                    utterance_id=parts[0].strip(),
                    filename=parts[1].strip(),
                    raw_transcription=parts[2].strip(),
                    num_samples=num_samples,
                    gender=parts[6].strip() if len(parts) > 6 else "",
                )
            )
    return records


def select_subset(
    records: Sequence[UtteranceRecord],
    *,
    limit: int = DEFAULT_SUBSET_SIZE,
    selection: str = DEFAULT_SELECTION,
    seed: int = DEFAULT_SEED,
) -> list[UtteranceRecord]:
    """Deterministically select a fixed subset of FLEURS utterances."""
    if limit <= 0:
        raise ValueError(f"limit must be >= 1, got {limit}")
    if selection not in VALID_SELECTIONS:
        raise ValueError(f"selection must be one of {VALID_SELECTIONS}, got {selection!r}")
    if not records:
        return []

    count = min(limit, len(records))
    if selection == "head":
        return list(records[:count])

    # Sort into a canonical order before seeded sampling so subset membership
    # depends only on `(records, seed, limit)`, not input line ordering.
    canonical = sorted(records, key=lambda rec: (rec.filename, rec.utterance_id))
    rng = random.Random(seed)
    return rng.sample(canonical, count)


def _download_file(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        logger.info("Using cached dataset file %s", dest.name)
        return dest

    tmp_path = dest.with_suffix(dest.suffix + ".part")
    logger.info("Downloading %s", url)
    req = Request(url, headers={"User-Agent": "voicebridge-bench-accuracy/0.1"})
    try:
        with urlopen(req, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as response:
            with tmp_path.open("wb") as out:
                while True:
                    chunk = response.read(_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    out.write(chunk)
        tmp_path.replace(dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


def ensure_fleurs_tr_tr(
    cache_dir: Path,
    *,
    revision: str = FLEURS_REVISION,
) -> tuple[Path, Path]:
    """Download FLEURS `tr_tr` `test.tsv` and `audio/test.tar.gz` into `cache_dir`."""
    tsv_url = f"{FLEURS_BASE_URL}/{revision}/data/{FLEURS_CONFIG}/{FLEURS_SPLIT}.tsv"
    tar_url = f"{FLEURS_BASE_URL}/{revision}/data/{FLEURS_CONFIG}/audio/{FLEURS_SPLIT}.tar.gz"
    tsv_path = _download_file(tsv_url, cache_dir / f"{FLEURS_SPLIT}.tsv")
    tar_path = _download_file(tar_url, cache_dir / f"{FLEURS_SPLIT}.tar.gz")
    return tsv_path, tar_path


def load_audio_from_tar(
    tar_path: Path,
    filenames: Sequence[str],
) -> dict[str, bytes]:
    """Extract only the requested audio files from a FLEURS `.tar.gz` into memory."""
    wanted = set(filenames)
    extracted: dict[str, bytes] = {}
    with tarfile.open(tar_path, "r:gz") as archive:
        for member in archive:
            if not member.isfile():
                continue
            basename = Path(member.name).name
            if basename not in wanted or basename in extracted:
                continue
            stream = archive.extractfile(member)
            if stream is None:
                continue
            extracted[basename] = stream.read()
            if len(extracted) == len(wanted):
                break

    missing = sorted(wanted - extracted.keys())
    if missing:
        raise FileNotFoundError(
            f"Missing {len(missing)} audio file(s) in {tar_path.name}: {missing[:5]}"
        )
    return extracted


def _read_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        try:
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    _, _, value = line.partition(":")
                    cleaned = value.strip()
                    if cleaned:
                        return cleaned
        except OSError:
            pass
    return platform.processor() or platform.machine() or "unknown"


def collect_hardware_info() -> dict[str, object]:
    """Collect non-identifying hardware and Python runtime metadata."""
    return {
        "cpu": _read_cpu_model(),
        "cpu_cores": os.cpu_count() or 0,
        "os": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
    }


def _sanitize_model_label(model_path: str) -> str:
    """Avoid leaking local filesystem paths into committed JSON summaries."""
    if "/" in model_path or "\\" in model_path:
        return Path(model_path).name
    return model_path


def evaluate_utterances(
    records: Sequence[UtteranceRecord],
    audio_by_filename: dict[str, bytes],
    transcriber: AudioTranscriber,
    *,
    include_transcripts: bool = False,
) -> tuple[AccuracyMetrics, list[UtteranceResult], float]:
    """Run the receiver's transcription + paste-sanitization path and score WER/CER."""
    references: list[str] = []
    hypotheses: list[str] = []
    utterance_results: list[UtteranceResult] = []
    total_elapsed = 0.0

    total = len(records)
    for idx, rec in enumerate(records, start=1):
        audio_bytes = audio_by_filename[rec.filename]
        started = time.perf_counter()
        raw_hyp = transcriber.transcribe(audio_bytes)
        hyp = sanitize_for_paste(raw_hyp)
        elapsed = time.perf_counter() - started
        total_elapsed += elapsed

        references.append(rec.raw_transcription)
        hypotheses.append(hyp)

        norm_ref = normalize_turkish_text(rec.raw_transcription)
        norm_hyp = normalize_turkish_text(hyp)
        utt_metrics = compute_error_rates([norm_ref], [norm_hyp], normalizer=lambda s: s)

        utterance_results.append(
            UtteranceResult(
                utterance_id=rec.utterance_id,
                filename=rec.filename,
                audio_seconds=round(rec.duration_seconds, 3),
                elapsed_seconds=round(elapsed, 3),
                wer=round(utt_metrics.wer, 6),
                cer=round(utt_metrics.cer, 6),
                reference_words=utt_metrics.reference_words,
                hypothesis_words=len(norm_hyp.split()) if norm_hyp else 0,
                reference_normalized=norm_ref if include_transcripts else None,
                hypothesis_normalized=norm_hyp if include_transcripts else None,
            )
        )
        logger.info(
            "[%d/%d] id=%s dur=%.1fs elapsed=%.1fs utt_wer=%.3f utt_cer=%.3f",
            idx,
            total,
            rec.utterance_id,
            rec.duration_seconds,
            elapsed,
            utt_metrics.wer,
            utt_metrics.cer,
        )

    corpus_metrics = compute_error_rates(references, hypotheses)
    return corpus_metrics, utterance_results, total_elapsed


def build_summary_payload(
    *,
    records: Sequence[UtteranceRecord],
    metrics: AccuracyMetrics,
    utterance_results: Sequence[UtteranceResult],
    total_elapsed_seconds: float,
    model_path: str,
    device: str,
    compute_type: str,
    language: str,
    initial_prompt: str,
    revision: str,
    selection: str,
    seed: int,
    limit: int,
    include_transcripts: bool = False,
) -> dict[str, object]:
    """Assemble a public-safe, reproducible JSON summary for the benchmark run."""
    total_audio_seconds = sum(rec.duration_seconds for rec in records)
    unique_sentences = len({rec.utterance_id for rec in records})
    rtf = (total_elapsed_seconds / total_audio_seconds) if total_audio_seconds > 0 else 0.0

    per_utterance = []
    for item in utterance_results:
        entry = asdict(item)
        if not include_transcripts:
            entry.pop("reference_normalized", None)
            entry.pop("hypothesis_normalized", None)
        per_utterance.append(entry)

    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": {
            "name": FLEURS_REPO_ID,
            "config": FLEURS_CONFIG,
            "split": FLEURS_SPLIT,
            "revision": revision,
            "license": FLEURS_LICENSE,
        },
        "selection": {
            "method": selection,
            "seed": seed if selection == "seeded" else None,
            "requested_limit": limit,
            "evaluated_utterances": len(records),
            "unique_sentences": unique_sentences,
            "total_audio_seconds": round(total_audio_seconds, 2),
        },
        "transcriber": {
            "model": _sanitize_model_label(model_path),
            "device": device,
            "compute_type": compute_type,
            "language": language,
            "initial_prompt": initial_prompt,
            "vad_filter": True,
            "beam_size": 5,
            "condition_on_previous_text": False,
        },
        "normalization": {
            "name": NORMALIZATION_VERSION,
            "steps": list(NORMALIZATION_STEPS),
        },
        "hardware": collect_hardware_info(),
        "metrics": {
            "wer": round(metrics.wer, 6),
            "wer_percent": round(metrics.wer * 100.0, 2),
            "cer": round(metrics.cer, 6),
            "cer_percent": round(metrics.cer * 100.0, 2),
            "word_substitutions": metrics.word_substitutions,
            "word_deletions": metrics.word_deletions,
            "word_insertions": metrics.word_insertions,
            "word_hits": metrics.word_hits,
            "reference_words": metrics.reference_words,
            "char_substitutions": metrics.char_substitutions,
            "char_deletions": metrics.char_deletions,
            "char_insertions": metrics.char_insertions,
            "char_hits": metrics.char_hits,
            "reference_chars": metrics.reference_chars,
            "elapsed_seconds": round(total_elapsed_seconds, 2),
            "realtime_factor": round(rtf, 3),
        },
        "utterances": per_utterance,
    }


def _build_parser() -> argparse.ArgumentParser:
    defaults = Config()
    parser = argparse.ArgumentParser(
        prog="python -m voicebridge.bench_accuracy",
        description="Benchmark VoiceBridge Turkish transcription WER/CER on FLEURS tr_tr.",
    )
    parser.add_argument(
        "--dataset-cache",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Directory to cache downloaded FLEURS files (default: ~/.cache/voicebridge/benchmarks/fleurs/tr_tr)",
    )
    parser.add_argument(
        "--revision",
        default=FLEURS_REVISION,
        help=f"Pinned HuggingFace commit SHA for {FLEURS_REPO_ID} (default: {FLEURS_REVISION})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SUBSET_SIZE,
        help=f"Number of utterances to evaluate (default: {DEFAULT_SUBSET_SIZE})",
    )
    parser.add_argument(
        "--selection",
        choices=VALID_SELECTIONS,
        default=DEFAULT_SELECTION,
        help="Subset selection mode: 'seeded' random sample or 'head' first N rows (default: seeded)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"PRNG seed for --selection seeded (default: {DEFAULT_SEED})",
    )
    parser.add_argument(
        "--model",
        default=defaults.model_path,
        help=f"Whisper model alias or local CTranslate2 path (default: {defaults.model_path})",
    )
    parser.add_argument(
        "--device",
        choices=sorted(VALID_DEVICES),
        default=defaults.device,
        help=f"Compute device (default: {defaults.device})",
    )
    parser.add_argument(
        "--compute-type",
        default=defaults.compute_type,
        help=f"CTranslate2 quantization type (default: {defaults.compute_type})",
    )
    parser.add_argument(
        "--language",
        default=defaults.language,
        help="ISO 639-1 language code, or empty string for auto-detection (default: auto)",
    )
    parser.add_argument(
        "--initial-prompt",
        default=defaults.initial_prompt,
        help="Optional initial_prompt passed to WhisperTranscriber (default: empty)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write the JSON benchmark summary",
    )
    parser.add_argument(
        "--include-transcripts",
        action="store_true",
        help="Include normalized reference/hypothesis strings in per-utterance JSON (off by default)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # Fail fast before downloading large files if optional `jiwer` is missing.
    _import_jiwer()

    tsv_path, tar_path = ensure_fleurs_tr_tr(args.dataset_cache.expanduser(), revision=args.revision)
    all_records = parse_fleurs_tsv(tsv_path)
    selected = select_subset(
        all_records,
        limit=args.limit,
        selection=args.selection,
        seed=args.seed,
    )
    audio_map = load_audio_from_tar(tar_path, [rec.filename for rec in selected])

    transcriber = WhisperTranscriber(
        model_path=args.model,
        device=args.device,
        compute_type=args.compute_type,
        language=args.language,
        initial_prompt=args.initial_prompt,
    )
    transcriber.load()

    resolved_device = args.device
    if resolved_device == "auto":
        import ctranslate2

        resolved_device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"

    metrics, utterance_results, total_elapsed = evaluate_utterances(
        selected,
        audio_map,
        transcriber,
        include_transcripts=args.include_transcripts,
    )
    summary = build_summary_payload(
        records=selected,
        metrics=metrics,
        utterance_results=utterance_results,
        total_elapsed_seconds=total_elapsed,
        model_path=args.model,
        device=resolved_device,
        compute_type=args.compute_type,
        language=args.language,
        initial_prompt=args.initial_prompt,
        revision=args.revision,
        selection=args.selection,
        seed=args.seed,
        limit=args.limit,
        include_transcripts=args.include_transcripts,
    )

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        logger.info("Wrote benchmark summary to %s", args.output)

    m = summary["metrics"]
    assert isinstance(m, dict)
    print(
        f"FLEURS {FLEURS_CONFIG}/{FLEURS_SPLIT} (n={len(selected)}, "
        f"model={_sanitize_model_label(args.model)}, device={resolved_device}, "
        f"compute_type={args.compute_type}, language={args.language or 'auto'}): "
        f"WER={m['wer_percent']:.2f}% CER={m['cer_percent']:.2f}% "
        f"(elapsed={m['elapsed_seconds']:.1f}s, RTF={m['realtime_factor']:.2f}x)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
