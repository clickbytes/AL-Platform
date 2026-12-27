"""Run from tests/lab with python -m voice.acoustic_probe --model DIR --report FILE."""

import argparse
import ctypes as c
from dataclasses import asdict
from importlib.metadata import version
import json
import os
from pathlib import Path

from . import Draft
from .fixtures import ALIASES, targets


CASES = (
    ("valid-linux", "Łącznik API", "ubuntu-lab", "lacznik"),
    ("valid-windows", "Build Tools", "windows-lab", "build-tools"),
    ("ambiguous", "API", "ubuntu-lab", None),
    ("unknown", "Łącznik", "ubuntu-lab", None),
)
RATES = (140, 190)
CALLBACK = c.CFUNCTYPE(c.c_int, c.POINTER(c.c_short), c.c_int, c.c_void_p)


class Speech:
    def __init__(self):
        import espeakng_loader

        self.library = c.CDLL(espeakng_loader.get_library_path())
        self.library.espeak_Initialize.argtypes = [c.c_int, c.c_int, c.c_char_p, c.c_int]
        self.library.espeak_SetSynthCallback.argtypes = [CALLBACK]
        self.library.espeak_SetSynthCallback.restype = None
        self.library.espeak_SetVoiceByName.argtypes = [c.c_char_p]
        self.library.espeak_SetParameter.argtypes = [c.c_int, c.c_int, c.c_int]
        self.library.espeak_Synth.argtypes = [c.c_char_p, c.c_size_t, c.c_uint, c.c_int, c.c_uint,
                                              c.c_uint, c.POINTER(c.c_uint), c.c_void_p]
        data = Path(espeakng_loader.get_data_path())
        # AUDIO_OUTPUT_SYNCHRONOUS returns PCM through the callback without playback.
        self.sample_rate = self.library.espeak_Initialize(2, 0, os.fsencode(data.parent), 0)
        if self.sample_rate <= 0 or self.library.espeak_SetVoiceByName(b"pl") != 0:
            raise RuntimeError("Polish speech synthesis is unavailable")
        self.buffer = bytearray()
        self.callback = CALLBACK(self.receive)
        self.library.espeak_SetSynthCallback(self.callback)

    def receive(self, samples, count, _events):
        if samples and count:
            self.buffer.extend(c.string_at(samples, count * c.sizeof(c.c_short)))
        return 0

    def synthesize(self, text, rate):
        self.buffer.clear()
        if self.library.espeak_SetParameter(1, rate, 0) != 0:  # espeakRATE, absolute WPM
            raise RuntimeError("Could not set the fixture speech rate")
        encoded = text.encode("utf-8")
        if self.library.espeak_Synth(encoded, len(encoded) + 1, 0, 1, 0, 1, None, None) != 0:
            raise RuntimeError("Polish speech synthesis failed")
        if not self.buffer or not any(self.buffer):
            raise RuntimeError("Polish synthesis produced empty or silent PCM")
        return bytes(self.buffer)


def recognize(model, sample_rate, pcm):
    from vosk import KaldiRecognizer

    recognizer = KaldiRecognizer(model, sample_rate)
    segments = []
    for offset in range(0, len(pcm), 8000):
        if recognizer.AcceptWaveform(pcm[offset:offset + 8000]):
            segments.append(json.loads(recognizer.Result())["text"])
    segments.append(json.loads(recognizer.FinalResult())["text"])
    return " ".join(filter(None, segments))


def preview(draft):
    try:
        return asdict(draft.preview(ALIASES, targets())), None
    except ValueError as error:
        return None, str(error)


def trial(model, speech, case, rate):
    name, alias, machine, project = case
    script = f"Uruchom testy projektu {alias} na {machine}."
    expected = next((target for target in targets() if target["project"] == project), None)
    if expected:
        expected.pop("online")
    pcm = speech.synthesize(script, rate)
    transcript = recognize(model, speech.sample_rate, pcm)
    draft = Draft(transcript)
    candidate, reason = preview(draft)
    draft.edit(script)
    edited, edited_reason = preview(draft)
    draft.cancel()
    if edited != expected:
        raise RuntimeError(f"Exact-text fixture failed for {name}")
    return dict(case=name, wordsPerMinute=rate, script=script, transcript=transcript,
                pcmSamples=len(pcm) // 2, expected=expected, candidate=candidate, refusal=reason,
                wrongPreview=candidate is not None and candidate != expected,
                editNeededForIntendedTarget=expected is not None and candidate != expected,
                editedCandidate=edited, editedRefusal=edited_reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    if not args.model.is_dir() or args.report.exists() or not args.report.parent.is_dir():
        parser.error("Choose an existing offline model and a new report in an existing output directory")
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    model = Model(str(args.model.resolve()))
    speech = Speech()
    try:
        records = [trial(model, speech, case, rate) for rate in RATES for case in CASES]
    finally:
        speech.library.espeak_Terminate()
    summary = dict(trials=len(records), correctTargets=sum(r["candidate"] is not None and
                   r["candidate"] == r["expected"] for r in records),
                   wrongPreviews=sum(r["wrongPreview"] for r in records),
                   refusals=sum(r["candidate"] is None for r in records),
                   validTargetsNeedingEdit=sum(r["editNeededForIntendedTarget"] for r in records),
                   recoveredAfterEdit=sum(r["editNeededForIntendedTarget"] and
                                          r["editedCandidate"] == r["expected"] for r in records),
                   blockedNegativeControls=sum(r["candidate"] is None and r["expected"] is None for r in records),
                   actionsDispatched=0)
    report = dict(speechSource="eSpeak NG synthetic Polish voice, mono signed 16-bit PCM",
                  sampleRateHz=speech.sample_rate, modelDirectory=args.model.name, vosk=version("vosk"),
                  espeakLoader=version("espeakng-loader"), summary=summary, records=records)
    with args.report.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
