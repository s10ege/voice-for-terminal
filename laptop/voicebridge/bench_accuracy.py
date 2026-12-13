"""Reproducible Turkish speech accuracy benchmark for VoiceBridge.

Evaluates the laptop receiver's own transcription path (`WhisperTranscriber` +
`sanitize_for_paste`) and computes corpus-level Word Error Rate (WER) and
Character Error Rate (CER) after Turkish-aware text normalization on either:

- `fleurs`: a fixed, seeded subset of Google FLEURS `tr_tr` (`test` split, CC-BY-4.0)
- `mixed`: the fixed mixed Turkish+English sentences in `MIXED_TR_EN_SENTENCES`,
  synthesized with edge-tts neural voices (synthetic speech, optimistic numbers)

Usage:
    python -m voicebridge.bench_accuracy fleurs --limit 100 --seed 42 --device cpu \\
        --output laptop/benchmarks/fleurs_tr_tr_summary.json
    python -m voicebridge.bench_accuracy mixed --device cpu \\
        --output laptop/benchmarks/mixed_tr_en_summary.json
"""

from __future__ import annotations

import argparse
import asyncio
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
from voicebridge.transcribe import (
    BEAM_SIZE,
    CONDITION_ON_PREVIOUS_TEXT,
    VAD_FILTER,
    WhisperTranscriber,
    decode_audio_bytes,
)


logger = logging.getLogger(__name__)

FLEURS_REPO_ID = "google/fleurs"
FLEURS_CONFIG = "tr_tr"
FLEURS_SPLIT = "test"
FLEURS_REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
FLEURS_LICENSE = "CC-BY-4.0"
FLEURS_BASE_URL = "https://huggingface.co/datasets/google/fleurs/resolve"
SAMPLE_RATE = 16000

DEFAULT_CACHE_DIR = Path.home() / ".cache" / "voicebridge" / "benchmarks" / "fleurs" / FLEURS_CONFIG
DEFAULT_SUBSET_SIZE = 100
DEFAULT_SEED = 42

MIXED_TR_EN_NAME = "voicebridge/mixed_tr_en_synthetic"
MIXED_TR_EN_SENTENCES: tuple[tuple[str, str, str], ...] = (
    ("mix01", "tr-TR-AhmetNeural", "Bu branch'te Claude Code için yeni bir shortcut ekleyelim."),
    ("mix02", "tr-TR-EmelNeural", "Pull request açmadan önce unit testleri tekrar çalıştır."),
    ("mix03", "tr-TR-AhmetNeural", "Docker container ayağa kalkınca loglara bir göz atalım."),
    ("mix04", "tr-TR-EmelNeural", "Deploy bitince staging ortamında smoke test yapacağım."),
    ("mix05", "tr-TR-AhmetNeural", "Bu fonksiyonu refactor edip ayrı bir module olarak export et."),
    ("mix06", "tr-TR-EmelNeural", "Tailscale bağlantısı koptuğu için webhook isteği timeout verdi."),
    ("mix07", "tr-TR-AhmetNeural", "Yarınki meeting'te sprint planning konusunu konuşalım."),
    ("mix08", "tr-TR-EmelNeural", "Frontend tarafında React state güncellenmiyor, bir bug var gibi."),
    ("mix09", "tr-TR-AhmetNeural", "Commit mesajını düzelttikten sonra main branch'e merge edebilirsin."),
    ("mix10", "tr-TR-EmelNeural", "API key'i environment variable olarak tanımla, koda yazma."),
    ("mix11", "tr-TR-AhmetNeural", "Database migration çalışmadan backend servisini restart etme."),
    ("mix12", "tr-TR-EmelNeural", "Laptop'ta GPU yoksa Whisper modeli CPU üzerinde çalışır."),
    ("mix13", "tr-TR-AhmetNeural", "Code review yorumlarını okuyup feedback'e göre düzenleme yapalım."),
    ("mix14", "tr-TR-EmelNeural", "Bu hafta içinde iOS uygulamasını TestFlight'a yüklememiz lazım."),
    ("mix15", "en-US-AriaNeural", "Run the unit tests and open a pull request when CI turns green."),
    ("mix16", "en-US-GuyNeural", "Please rebase this branch on main before you merge it."),
    ("mix17", "en-US-AriaNeural", "The server returned a timeout error after the deploy finished."),
    ("mix18", "en-US-GuyNeural", "Add a keyboard shortcut that pastes the transcript into the editor."),
)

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
    """Single benchmark utterance: audio filename, reference transcript and 16 kHz length."""

    utterance_id: str
    filename: str
    raw_transcription: str
    num_samples: int

    @property
    def duration_seconds(self) -> float:
        return self.num_samples / float(SAMPLE_RATE)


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
                )
            )
    return records


def select_subset(
    records: Sequence[UtteranceRecord],
    *,
    limit: int = DEFAULT_SUBSET_SIZE,
    seed: int = DEFAULT_SEED,
) -> list[UtteranceRecord]:
    """Deterministically select a fixed, seeded subset of FLEURS utterances."""
    if limit <= 0:
        raise ValueError(f"limit must be >= 1, got {limit}")
    if not records:
        return []

    count = min(limit, len(records))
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


def _import_edge_tts():
    try:
        import edge_tts
    except ImportError as exc:
        raise RuntimeError(
            "The optional `edge-tts` package is required to synthesize the mixed set. "
            "Install it with: pip install -e 'laptop[bench]'"
        ) from exc
    return edge_tts


async def _synthesize_speech(text: str, voice: str) -> bytes:
    edge_tts = _import_edge_tts()
    chunks: list[bytes] = []
    async for chunk in edge_tts.Communicate(text, voice).stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)


def synthesize_mixed_tr_en(
    synthesize: Callable[[str, str], bytes] = lambda text, voice: asyncio.run(
        _synthesize_speech(text, voice)
    ),
) -> tuple[list[UtteranceRecord], dict[str, bytes]]:
    """Synthesize `MIXED_TR_EN_SENTENCES` into in-memory MP3 clips with their 16 kHz lengths."""
    records: list[UtteranceRecord] = []
    audio_by_filename: dict[str, bytes] = {}
    for utterance_id, voice, text in MIXED_TR_EN_SENTENCES:
        filename = f"{utterance_id}.mp3"
        audio = synthesize(text, voice)
        audio_by_filename[filename] = audio
        records.append(
            UtteranceRecord(
                utterance_id=utterance_id,
                filename=filename,
                raw_transcription=text,
                num_samples=len(decode_audio_bytes(audio, SAMPLE_RATE)),
            )
        )
    return records, audio_by_filename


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
        "logical_cpus": os.cpu_count() or 0,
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
    dataset: dict[str, object],
    selection: dict[str, object],
    records: Sequence[UtteranceRecord],
    metrics: AccuracyMetrics,
    utterance_results: Sequence[UtteranceResult],
    total_elapsed_seconds: float,
    model_path: str,
    device: str,
    compute_type: str,
    language: str,
    initial_prompt: str,
) -> dict[str, object]:
    """Assemble a public-safe, reproducible JSON summary for the benchmark run."""
    total_audio_seconds = sum(rec.duration_seconds for rec in records)
    unique_sentences = len({rec.utterance_id for rec in records})
    rtf = (total_elapsed_seconds / total_audio_seconds) if total_audio_seconds > 0 else 0.0

    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": dataset,
        "selection": {
            **selection,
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
            "vad_filter": VAD_FILTER,
            "beam_size": BEAM_SIZE,
            "condition_on_previous_text": CONDITION_ON_PREVIOUS_TEXT,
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
        "utterances": [asdict(item) for item in utterance_results],
    }


def _build_parser() -> argparse.ArgumentParser:
    defaults = Config()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--model",
        default=defaults.model_path,
        help=f"Whisper model alias or local CTranslate2 path (default: {defaults.model_path})",
    )
    common.add_argument(
        "--device",
        choices=sorted(VALID_DEVICES),
        default=defaults.device,
        help=f"Compute device (default: {defaults.device})",
    )
    common.add_argument(
        "--compute-type",
        default=defaults.compute_type,
        help=f"CTranslate2 quantization type (default: {defaults.compute_type})",
    )
    common.add_argument(
        "--language",
        default=defaults.language,
        help="ISO 639-1 language code, or empty string for auto-detection (default: auto)",
    )
    common.add_argument(
        "--initial-prompt",
        default=defaults.initial_prompt,
        help="Optional initial_prompt passed to WhisperTranscriber (default: empty)",
    )
    common.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write the JSON benchmark summary",
    )

    parser = argparse.ArgumentParser(
        prog="python -m voicebridge.bench_accuracy",
        description="Benchmark VoiceBridge Turkish transcription WER/CER.",
    )
    datasets = parser.add_subparsers(dest="dataset", required=True)
    fleurs = datasets.add_parser(
        "fleurs",
        parents=[common],
        help=f"Seeded subset of {FLEURS_REPO_ID} {FLEURS_CONFIG}/{FLEURS_SPLIT} ({FLEURS_LICENSE})",
    )
    fleurs.add_argument(
        "--dataset-cache",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Directory to cache downloaded FLEURS files (default: ~/.cache/voicebridge/benchmarks/fleurs/tr_tr)",
    )
    fleurs.add_argument(
        "--revision",
        default=FLEURS_REVISION,
        help=f"Pinned HuggingFace commit SHA for {FLEURS_REPO_ID} (default: {FLEURS_REVISION})",
    )
    fleurs.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SUBSET_SIZE,
        help=f"Number of utterances to evaluate (default: {DEFAULT_SUBSET_SIZE})",
    )
    fleurs.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"PRNG seed for the subset sample (default: {DEFAULT_SEED})",
    )
    datasets.add_parser(
        "mixed",
        parents=[common],
        help="Fixed mixed Turkish+English sentences synthesized with edge-tts (synthetic speech)",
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

    if args.dataset == "fleurs":
        tsv_path, tar_path = ensure_fleurs_tr_tr(
            args.dataset_cache.expanduser(), revision=args.revision
        )
        selected = select_subset(parse_fleurs_tsv(tsv_path), limit=args.limit, seed=args.seed)
        audio_map = load_audio_from_tar(tar_path, [rec.filename for rec in selected])
        dataset: dict[str, object] = {
            "name": FLEURS_REPO_ID,
            "config": FLEURS_CONFIG,
            "split": FLEURS_SPLIT,
            "revision": args.revision,
            "license": FLEURS_LICENSE,
        }
        selection: dict[str, object] = {"seed": args.seed, "requested_limit": args.limit}
    else:
        selected, audio_map = synthesize_mixed_tr_en()
        dataset = {
            "name": MIXED_TR_EN_NAME,
            "source": "voicebridge.bench_accuracy.MIXED_TR_EN_SENTENCES synthesized with edge-tts",
            "speech": "synthetic (neural TTS); cleaner than real speech, so error rates are optimistic",
            "voices": sorted({voice for _, voice, _ in MIXED_TR_EN_SENTENCES}),
        }
        selection = {}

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
    )
    summary = build_summary_payload(
        dataset=dataset,
        selection=selection,
        records=selected,
        metrics=metrics,
        utterance_results=utterance_results,
        total_elapsed_seconds=total_elapsed,
        model_path=args.model,
        device=resolved_device,
        compute_type=args.compute_type,
        language=args.language,
        initial_prompt=args.initial_prompt,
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
        f"{dataset['name']} (n={len(selected)}, "
        f"model={_sanitize_model_label(args.model)}, device={resolved_device}, "
        f"compute_type={args.compute_type}, language={args.language or 'auto'}): "
        f"WER={m['wer_percent']:.2f}% CER={m['cer_percent']:.2f}% "
        f"(elapsed={m['elapsed_seconds']:.1f}s, RTF={m['realtime_factor']:.2f}x)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
