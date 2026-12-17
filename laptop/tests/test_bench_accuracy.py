"""Unit tests for the Turkish accuracy benchmark normalization, selection, and scoring."""

from __future__ import annotations

import builtins
import io
from pathlib import Path
import tarfile
import wave

import faster_whisper
import pytest

from voice_for_terminal.bench_accuracy import (
    MIXED_TR_EN_SENTENCES,
    UtteranceRecord,
    _sanitize_model_label,
    build_summary_payload,
    compute_error_rates,
    evaluate_utterances,
    load_audio_from_tar,
    normalize_turkish_text,
    parse_fleurs_tsv,
    select_subset,
    synthesize_mixed_tr_en,
)
from voice_for_terminal.transcribe import WhisperTranscriber


def _silent_wav(num_samples: int, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * num_samples)
    return buf.getvalue()


def test_normalize_turkish_casing_handles_dotted_and_dotless_i() -> None:
    assert normalize_turkish_text("İSTANBUL") == "istanbul"
    assert normalize_turkish_text("IRAK") == "ırak"
    assert normalize_turkish_text("IŞIK ve İLK") == "ışık ve ilk"
    # Decomposed NFD 'I' + combining dot above should normalize to dotted 'i', not 'ı'.
    assert normalize_turkish_text("I\u0307zmir") == "izmir"
    # Pre-broken lowercase 'i' + combining dot above (as produced by naive Python .lower() on 'İ').
    assert normalize_turkish_text("i\u0307lk") == "ilk"
    assert normalize_turkish_text("ÇĞÖŞÜ çğöşü") == "çğöşü çğöşü"


def test_normalize_turkish_punctuation_and_apostrophes() -> None:
    raw = "Bişkek'in, Asunción’un ve \"anarşi\" — 2005/2006! (yüzde-50)?"
    assert normalize_turkish_text(raw) == "bişkekin asunciónun ve anarşi 2005 2006 yüzde 50"
    assert normalize_turkish_text("İstanbul'da") == normalize_turkish_text("istanbul’da")
    assert normalize_turkish_text("İstanbul'da") == normalize_turkish_text("istanbulda")
    assert normalize_turkish_text("  ... --- !!!  ") == ""


def test_compute_error_rates_exact_match_after_normalization() -> None:
    refs = ["İlk olarak, İstanbul'da yağmur başladı!", "Işık hızı."]
    hyps = ["ilk olarak istanbul’da yağmur başladı", "ışık hızı"]
    metrics = compute_error_rates(refs, hyps)

    assert metrics.utterance_count == 2
    assert metrics.wer == 0.0
    assert metrics.cer == 0.0
    assert metrics.word_substitutions == 0
    assert metrics.word_deletions == 0
    assert metrics.word_insertions == 0
    assert metrics.word_hits == 7
    assert metrics.reference_words == 7


def test_compute_error_rates_counts_word_and_char_errors() -> None:
    # Reference normalized: "merhaba dünya" (2 words, 13 chars)
    # Hypothesis normalized: "merhaba dunya" (1 word sub, 1 char sub: ü -> u)
    metrics = compute_error_rates(["Merhaba, dünya!"], ["merhaba dunya"])

    assert metrics.wer == pytest.approx(0.5)
    assert metrics.word_substitutions == 1
    assert metrics.word_deletions == 0
    assert metrics.word_insertions == 0
    assert metrics.word_hits == 1
    assert metrics.reference_words == 2

    assert metrics.cer == pytest.approx(1 / 13)
    assert metrics.char_substitutions == 1
    assert metrics.char_hits == 12
    assert metrics.reference_chars == 13


def test_compute_error_rates_validation_errors() -> None:
    with pytest.raises(ValueError, match="length mismatch"):
        compute_error_rates(["bir"], ["bir", "iki"])

    with pytest.raises(ValueError, match="At least one"):
        compute_error_rates([], [])

    with pytest.raises(ValueError, match="all empty"):
        compute_error_rates(["!!!"], ["merhaba"])


def test_compute_error_rates_reports_missing_optional_jiwer(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object):
        if name == "jiwer":
            raise ImportError("No module named 'jiwer'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match=r"laptop\[bench\]"):
        compute_error_rates(["merhaba"], ["merhaba"])


def test_parse_fleurs_tsv_and_errors(tmp_path: Path) -> None:
    tsv = tmp_path / "test.tsv"
    tsv.write_text(
        "\n".join(
            [
                "101\tclip1.wav\tMerhaba dünya.\tmerhaba dünya\tm e r\t32000\tFEMALE",
                "102\tclip2.wav\tİyi günler.\tiyi günler\ti y i\t16000",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    records = parse_fleurs_tsv(tsv)
    assert len(records) == 2
    assert records[0].utterance_id == "101"
    assert records[0].filename == "clip1.wav"
    assert records[0].raw_transcription == "Merhaba dünya."
    assert records[0].duration_seconds == pytest.approx(2.0)
    assert records[1].raw_transcription == "İyi günler."

    bad_cols = tmp_path / "bad_cols.tsv"
    bad_cols.write_text("101\tonly_two_cols\n", encoding="utf-8")
    with pytest.raises(ValueError, match="at least 6 tab-separated columns"):
        parse_fleurs_tsv(bad_cols)

    bad_samples = tmp_path / "bad_samples.tsv"
    bad_samples.write_text("101\ta.wav\traw\tnorm\tchars\tnot_an_int\tMALE\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid sample count"):
        parse_fleurs_tsv(bad_samples)


def test_select_subset_is_seeded_and_order_invariant() -> None:
    records = [
        UtteranceRecord(str(i), f"clip_{i:02d}.wav", f"Cümle {i}.", 16000)
        for i in range(10)
    ]

    # Seeded selection must be invariant to input row order.
    s1 = select_subset(records, limit=4, seed=42)
    s2 = select_subset(list(reversed(records)), limit=4, seed=42)
    assert s1 == s2
    assert len(s1) == 4

    s3 = select_subset(records, limit=4, seed=99)
    assert s3 != s1

    # Clamps cleanly if limit exceeds dataset size.
    assert {r.filename for r in select_subset(records, limit=50)} == {r.filename for r in records}

    with pytest.raises(ValueError, match="limit must be >= 1"):
        select_subset(records, limit=0)


def test_synthesize_mixed_tr_en_builds_records_from_committed_sentences() -> None:
    calls: list[tuple[str, str]] = []

    def fake_synthesize(text: str, voice: str) -> bytes:
        calls.append((text, voice))
        return _silent_wav(8000 + len(calls))

    records, audio = synthesize_mixed_tr_en(fake_synthesize)

    assert calls == [(text, voice) for _, voice, text in MIXED_TR_EN_SENTENCES]
    assert [r.raw_transcription for r in records] == [text for _, _, text in MIXED_TR_EN_SENTENCES]
    assert [r.num_samples for r in records] == [8000 + i for i in range(1, len(calls) + 1)]
    assert records[0].duration_seconds == pytest.approx(8001 / 16000)
    assert len({r.filename for r in records}) == len(records)
    assert set(audio) == {r.filename for r in records}


def test_load_audio_from_tar_and_missing_error(tmp_path: Path) -> None:
    tar_path = tmp_path / "test.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name, payload in [("test/a.wav", b"RIFF-A"), ("test/b.wav", b"RIFF-B")]:
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))

    loaded = load_audio_from_tar(tar_path, ["b.wav"])
    assert loaded == {"b.wav": b"RIFF-B"}

    with pytest.raises(FileNotFoundError, match="Missing 1 audio file"):
        load_audio_from_tar(tar_path, ["a.wav", "missing.wav"])


def test_evaluate_utterances_and_summary_payload_privacy() -> None:
    records = [
        UtteranceRecord("1", "a.wav", "İstanbul'da hava güzel.", 16000),
        UtteranceRecord("2", "b.wav", "Işık hızla yayılır.", 32000),
    ]
    audio = {"a.wav": b"audio-a", "b.wav": b"audio-b"}

    class FakeTranscriber:
        def __init__(self) -> None:
            self.seen: list[bytes] = []

        def transcribe(self, audio_bytes: bytes) -> str:
            self.seen.append(audio_bytes)
            if audio_bytes == b"audio-a":
                # Include newline to verify sanitize_for_paste runs in the benchmark path.
                return "İstanbul'da\nhava güzel."
            return "Işık hızlı yayılır."

    fake = FakeTranscriber()
    metrics, utt_results, elapsed = evaluate_utterances(records, audio, fake)

    assert fake.seen == [b"audio-a", b"audio-b"]
    assert metrics.utterance_count == 2
    assert metrics.word_substitutions == 1  # hızla -> hızlı
    assert metrics.reference_words == 6
    assert metrics.wer == pytest.approx(1 / 6)
    assert elapsed >= 0.0
    assert len(utt_results) == 2
    assert utt_results[0].wer == 0.0

    summary = build_summary_payload(
        dataset={"name": "google/fleurs", "revision": "abc123"},
        selection={"seed": 42, "requested_limit": 2},
        records=records,
        metrics=metrics,
        utterance_results=utt_results,
        total_elapsed_seconds=elapsed,
        model_path="/home/secretuser/models/large-v3-turbo",
        device="cpu",
        compute_type="int8",
        language="",
        initial_prompt="",
    )
    assert summary["dataset"] == {"name": "google/fleurs", "revision": "abc123"}
    assert summary["selection"]["seed"] == 42
    assert summary["selection"]["requested_limit"] == 2
    assert summary["selection"]["evaluated_utterances"] == 2
    assert summary["selection"]["total_audio_seconds"] == pytest.approx(3.0)
    assert summary["transcriber"]["model"] == "large-v3-turbo"
    assert "secretuser" not in str(summary)
    assert set(summary["utterances"][0]) == {
        "utterance_id",
        "filename",
        "audio_seconds",
        "elapsed_seconds",
        "wer",
        "cer",
        "reference_words",
        "hypothesis_words",
    }
    assert _sanitize_model_label("large-v3-turbo") == "large-v3-turbo"
    assert _sanitize_model_label("/tmp/private/custom-model") == "custom-model"


def test_summary_reports_decoding_settings_the_receiver_passes_to_whisper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class FakeWhisperModel:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def transcribe(self, audio: object, **kwargs: object):
            seen.update(kwargs)
            return iter(()), None

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    transcriber = WhisperTranscriber("large-v3-turbo", device="cpu")
    record = UtteranceRecord("1", "a.wav", "merhaba", 16000)
    metrics, utt_results, elapsed = evaluate_utterances(
        [record], {"a.wav": _silent_wav(16000)}, transcriber
    )

    summary = build_summary_payload(
        dataset={},
        selection={},
        records=[record],
        metrics=metrics,
        utterance_results=utt_results,
        total_elapsed_seconds=elapsed,
        model_path="large-v3-turbo",
        device="cpu",
        compute_type="int8",
        language="",
        initial_prompt="",
    )
    for key in ("vad_filter", "beam_size", "condition_on_previous_text"):
        assert summary["transcriber"][key] == seen[key]
