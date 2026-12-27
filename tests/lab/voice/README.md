# Polish speech preview probe

The probe checks whether an offline recognizer can produce a transcript that AL resolves to the intended project, machine and Git revision. Four fixed phrases cover two valid mixed-language project names, an ambiguous alias and an unknown alias. Each phrase is spoken by the same synthetic Polish voice at 140 and 190 words per minute. eSpeak NG returns mono PCM directly to the process. Vosk recognizes the samples with its default model vocabulary. The probe passes the unmodified transcript to `Draft.preview`, replaces it with the original fixture text to simulate manual correction, previews again and cancels the draft.

Use Python with local copies of `vosk==0.3.45`, `espeakng-loader==0.2.4` and the extracted `vosk-model-small-pl-0.22` model. The observed SHA-256 of the model ZIP was `c4cd16498ea544f446f9e9a55cbd602b71cfe5a2b6f2b0834d81e1b6fce15f0d`. Run from `tests/lab` and choose a new output file outside the checkout.

```sh
python -B -m voice.acoustic_probe --model /path/to/vosk-model-small-pl-0.22 --report /private/build/polish-acoustic.json
```

Inspect the raw transcript and refusal for each case. A rejected negative control can fail on sentence structure before AL checks its alias. The report distinguishes that result from the alias check after editing. The test measures one synthetic voice under clean acoustic conditions and keeps audio in memory. Results for human speakers, phone microphones and background noise require separate trials.

The Polish model and its license are listed in the [Vosk model catalogue](https://alphacephei.com/vosk/models). Speech synthesis uses [eSpeak NG](https://github.com/espeak-ng/espeak-ng).
