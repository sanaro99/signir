# SignIR-Check: did the translation keep the meaning?

When a computer translates English into sign language, it can get most of the signs right and still change the meaning.
It might drop a "not", or turn 3 into 9. SignIR-Check is a small tool that looks for exactly those mistakes and shows
you the words behind every answer.

It is a research prototype by Sanchit and Vedant, built as an independent study at the University of Washington.

## See it in one example

The translation it checks is *gloss*: American Sign Language (ASL) signs written down as capitalized words.

| English | Gloss | What SignIR-Check says |
|---|---|---|
| Alice buys **3** apples. | `fs-ALICE BUY 9 APPLE` | **Mismatch:** the English says 3, the translation says 9 |
| Bob does **not** like dogs. | `fs-BOB LIKE DOG` (no head-shake) | **Missing:** the "not" is gone |

(`fs-` means the name is spelled out letter by letter.)

Common scoring methods count how many signs match, so both translations still score well: the first one even gets a
perfect 1.00. But a viewer would get the wrong message.

This is the demo page checking the first example. The numbers that don't agree are highlighted in red:

<img src="docs/demo-screenshot.png" width="820" alt="The SignIR-Check demo page. The English says 3 apples and the gloss says 9 APPLE. Numbers is marked Mismatch; people and things, action, and who did what are marked Match; negation is marked Unknown. The sign-matching score next to it is a perfect 1.00.">

## The big picture

SignIR-Check is one step in a larger project called GenSL, which shows a 3D signer next to online videos. The colored
box is the part in **this** repository.

![Six steps from a video's speech to signing: listen, write it down, translate, check meaning, plan, sign. This repository covers step 4, checking the meaning. The sign-lang-gen repository covers the other steps, and a separate repository holds the demo web page.](docs/how-it-fits.svg)

| Repository | What it does, in one line |
|---|---|
| [sign-lang-gen](https://github.com/sanaro99/sign-lang-gen) | The main project: hears the video, translates it, plans the signing and shows the signer |
| **signir** (you are here) | The fact-checker: makes sure the translation didn't change the meaning |
| [sign-lang-gen-avatar](https://github.com/sanaro99/sign-lang-gen-avatar) | The demo page: shows the same 3D signer in an ordinary browser tab |

**How they connect:** sign-lang-gen sends each English sentence and its translation here before anything is signed. If
SignIR-Check raises an alarm it is confident about, sign-lang-gen translates again and keeps the best version. You can also use
SignIR-Check on its own.

## How it works

```mermaid
flowchart LR
    E["English sentence"] --> EF["Facts found<br/>in the English"]
    G["Gloss<br/>(the translation)"] --> GF["Facts found<br/>in the gloss"]
    EF --> C{"Compare<br/>with fixed rules"}
    GF --> C
    C --> R["An answer for each fact,<br/>with the words behind it"]
```

Each side is read **separately**. The part that reads the gloss never sees the English, so it can't fill in a missing
fact by peeking. The comparison uses fixed rules, not an AI's opinion, so the same input always gives the same result.

It looks at five kinds of facts: **who or what** is involved, the **action**, whether it is **negative** ("not"),
**numbers**, and **who did what to whom**. Each one gets one of four answers:

| Answer | Meaning |
|---|---|
| **Match** | Both sides say the same thing |
| **Mismatch** | The two sides disagree |
| **Missing** | The English says it, but the translation shows no sign of it |
| **Unknown** | There isn't enough evidence to tell, so it says so instead of guessing |

"Unknown" matters in ASL. A signer can say "not" with just a head-shake, so a missing `NOT` is not proof of a mistake.

## How well does it work?

We took correct translations, planted one mistake in each, and counted how often the tool noticed:

| Planted mistake | Noticed |
|---|---|
| Added a "not" | all of them (227 of 227) |
| Removed a "not" | 84% |
| Changed a number | 52% |
| Swapped a person or thing | 51% |
| Swapped the action | 35% |
| Reversed who did what to whom | 7% |

It also raised an alarm on 21% of 588 *correct* translations, or 11% counting only the alarms it was confident about.
Most of those were false alarms.

**Read these as early numbers.** We improved the tool while looking at the same data, so they are probably too kind.
The fair test is still ahead: 150 translations we have [set aside and never looked at](reports/heldout-v1/README.md),
to be labeled by people first. See the [full results](reports/false-alarms-2026-11-10/README.md).

## What it doesn't do

- It **does not translate**. It only checks translations that already exist.
- It **does not judge whether the signing is good ASL**. A "match" only means that one fact survived. Only fluent
  signers can judge the rest.
- It **works on written gloss**, not on videos of people signing.
- It can be fooled by synonyms, pointing, and signs that describe a shape or movement.

## Try it

You need Python 3.11 or newer. It runs on an ordinary computer, with no account or paid service.

**1. Download and install**

```bash
git clone https://github.com/sanaro99/signir.git
cd signir
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[natural]"
python -m pip install https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl
```

On Windows, replace the `source` line with `.\.venv\Scripts\Activate.ps1`.

**2. Open the demo page**

```bash
python demo/server.py
```

Go to <http://127.0.0.1:8765>, pick an example or type your own, and see the facts highlighted on both sides. Nothing
leaves your computer.

**3. Or check one sentence from the command line**

```bash
python -m signir check --english "Alice buys 3 apples." --gloss "fs-ALICE BUY 9 APPLE"
```

## Learn more

| I want to... | Go here |
|---|---|
| See every command, check whole files or repeat our tests | [User guide](docs/user-guide.md) |
| Understand the design | [Architecture overview](docs/architecture-overview.md) |
| Read the exact format and rules | [SignIR specification](docs/signir-spec.md) |
| Help label the fair test | [Labeling guide](docs/annotation-guide.md) |
| Run the large-model experiment on a DGX Spark (a desktop AI computer) | [DGX Spark guide](docs/DGX_SPARK_RUN_GUIDE.md) |

## License

The code is under [GPL-3.0](LICENSE): you can use and change it, but if you share a version, you must share its code
under the same license. Credits for code by others are in [THIRD_PARTY.md](THIRD_PARTY.md). The research sentences we
tested on have their own rules and are not included here.
