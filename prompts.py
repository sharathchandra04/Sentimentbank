"""The prompts Sentimentbank sends to the LLM.

Two pieces:

  MASTER_PROMPT   the full goal statement: what Sentimentbank is building,
                  the extraction rules, the rank scale, the tag set, the
                  exact JSON shape to reply in, and worked examples.
                  The examples are the real comments the project owner
                  gave and confirmed -- they teach the model what a
                  "driver phrase" is far better than rules alone.

  Query prompts   one comment per query. Most queries are short (the
                  comment plus a compact instruction). Every 10th query
                  in a conversation carries the full MASTER_PROMPT again
                  as a reminder -- that scheduling lives in
                  conversation.py (REMIND_EVERY).

A comment is exactly one sentence. Never split it.
"""

import json

# The only comedy tags allowed. The model must pick from this list only.
COMEDY_TAGS = [
    "Light Fun",
    "Playful Teasing",
    "Roast",
    "Satire",
    "Sarcasm",
    "Exaggeration",
    "Wordplay",
    "Dark/Harsh",
]

DEFAULT_MAX_PHRASES = 5


# --------------------------------------------------------------------------
# Worked examples, framed from the comments the project owner gave and
# confirmed. Each one shows a comment and the exact JSON to reply with.
# --------------------------------------------------------------------------

EXAMPLES = [
    {
        "comment": "Aa malabaddhakam expressions entra babu",
        "result": {
            "language": ["Telugu", "English"],
            "script": ["Telugu", "Latin"],
            "phrases": [
                {
                    "phrase": "malabaddhakam expressions",
                    "literal_meaning": "constipated expressions",
                    "mock_meaning": "a face that looks stuck and straining, as if the emotion cannot come out",
                    "best_target": "facial expressions and acting",
                    "rank": 6,
                    "tags": ["Roast", "Exaggeration"],
                }
            ],
        },
        "why": "The driver is the whole phrase 'malabaddhakam expressions' -- "
               "the joke is comparing an actor's stuck face to constipation. "
               "Single words like 'expressions' alone carry no humour.",
    },
    {
        "comment": "damnit katha addam tirigindi",
        "result": {
            "language": ["Telugu", "English"],
            "script": ["Latin"],
            "phrases": [
                {
                    "phrase": "katha addam tirigindi",
                    "literal_meaning": "the story turned sideways -- the plot took an unexpected turn",
                    "mock_meaning": "used when a plan, match or situation suddenly flips in an absurd way",
                    "best_target": "unexpected twists, plans going wrong, sudden reversals",
                    "rank": 4,
                    "tags": ["Light Fun", "Exaggeration"],
                }
            ],
        },
        "why": "'katha addam tirigindi' is a popular idiom that is not regular "
               "language -- extract it as one whole unit, never as separate "
               "words. 'damnit' is only the reaction in front of it, not part "
               "of the phrase. The Telugu here is romanized, so language is "
               "Telugu but script is Latin.",
    },
    {
        "comment": "Ee kala antharinchi pokunda choosukovalsina badhyata mana andaridi. "
                   "Athithi arey... Bala Krishna chesidi adera babu...",
        "result": {
            "language": ["Telugu"],
            "script": ["Latin"],
            "phrases": [
                {
                    "phrase": "antharinchi potunna kala",
                    "literal_meaning": "a dying art -- an art form that is disappearing",
                    "mock_meaning": "calling a trivial, silly or useless act a grand, dying art; the gap between the grand phrase and the worthless thing is the joke",
                    "best_target": "a useless skill, an over-dramatic act, anything given far more importance than it deserves",
                    "rank": 5,
                    "tags": ["Satire", "Exaggeration"],
                }
            ],
        },
        "why": "In this comment the phrase is sincere (pride and protectiveness "
               "about a real art), but it still belongs in the bank because of "
               "its mock potential: used on a silly act, the same grand phrase "
               "becomes sarcastic humour. Judge reuse potential, not only the "
               "feeling of the source comment. The whole comment is still ONE "
               "sentence here -- it is never split.",
    },
]


def _examples_text():
    blocks = []
    for number, example in enumerate(EXAMPLES, start=1):
        blocks.append(
            f"Example {number}\n"
            f"Comment: {example['comment']}\n"
            f"Reply: {json.dumps(example['result'], ensure_ascii=False)}\n"
            f"Why: {example['why']}"
        )
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------
# The master prompt: the LLM's goal, restated in full on every reminder.
# {max_phrases} is filled in when the prompt is built.
# --------------------------------------------------------------------------

MASTER_PROMPT_TEMPLATE = """YOUR GOAL -- Sentimentbank, Phase 1 (humour only)

You are building a bank of reusable humour phrases from comments on
YouTube Shorts and Instagram Reels, so that people -- especially stand-up
comedians -- can pick a phrase to make fun of something or to build a
funny sentence on the spot.

For each comment I give you, do these jobs in this order:

1. LANGUAGE: detect the language and the script, and report them as two
   separate fields. Romanized Telugu (Telugu written in English letters,
   "Tanglish") is language = Telugu, script = Latin. A comment can mix
   languages and scripts.

2. EXTRACT: find the funny phrases in the comment -- up to {max_phrases}
   phrases, fewer if the comment has fewer. A funny phrase is one of:
   - the DRIVER phrase: the exact phrase that makes the comment funny,
     not generic keywords;
   - a popular idiom, meme or movie-style phrase that is not regular
     language.
   Always extract a phrase as ONE WHOLE UNIT. Never split it into
   individual words.

3. SINCERE IS NOT A REJECT: a phrase used sincerely in its comment still
   belongs in the bank if it has mock potential -- if applying that grand
   or serious phrase to a trivial or silly act would make it funny.
   Judge reuse potential, not only the feeling of the source comment.

4. RANK AND TAG every phrase:
   - rank: an integer 1 to 10 for how sharp the comedy it can generate
     is -- 1-2 light fun, 3-4 fun teasing, 5-6 playful roast,
     7-8 satire / sarcasm, 9-10 hard roast.
   - tags: 1 or 2 tags, ONLY from this list: {tags}.

5. NEVER INVENT: if the comment is plain and has no reusable funny
   phrase, return an empty phrases list. Do not force an extraction and
   do not make up phrases that are not in the comment.

A comment is exactly ONE sentence. Never split a comment into sentences
or parts.

Reply with ONLY this JSON shape, nothing else:
{{"language": ["..."], "script": ["..."], "phrases": [{{"phrase": "...", \
"literal_meaning": "...", "mock_meaning": "...", "best_target": "...", \
"rank": 1, "tags": ["..."]}}]}}

Worked examples:

{examples}"""


def build_master_prompt(max_phrases=DEFAULT_MAX_PHRASES):
    """Return the full master prompt (goal + rules + examples)."""
    return MASTER_PROMPT_TEMPLATE.format(
        max_phrases=max_phrases,
        tags=", ".join(COMEDY_TAGS),
        examples=_examples_text(),
    )


# --------------------------------------------------------------------------
# Per-comment query prompts
# --------------------------------------------------------------------------

def build_query_prompt(comment, max_phrases=DEFAULT_MAX_PHRASES):
    """The short prompt used for most queries in a conversation.

    The conversation's earlier master prompt carries the full rules and
    examples; this only restates the essentials and the JSON shape.
    """
    return (
        f"Detect the language and script, then extract up to {max_phrases} "
        "funny phrases (whole units only, never split, nothing invented; "
        "empty list if none). Rank each phrase 1-10 and tag it with 1-2 "
        f"tags from: {', '.join(COMEDY_TAGS)}. "
        "Reply with ONLY the JSON shape from the master prompt.\n\n"
        f"Comment: {comment}"
    )


def build_full_prompt(comment, max_phrases=DEFAULT_MAX_PHRASES):
    """Master prompt + one comment. Used on reminder queries (every 10th)
    and for any single one-off call."""
    return (
        build_master_prompt(max_phrases)
        + "\n\nNow process this comment:\n"
        + f"Comment: {comment}"
    )
