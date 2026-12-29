"""A conversation with the LLM that never lets it forget its goal.

The rule (from the project owner): once a conversation starts, every 10
queries the LLM must be reminded of its goal using the master prompt.

How it works
------------
- start() begins a fresh conversation: the query counter resets to 0.
- Query 1 carries the full master prompt (goal + rules + the worked
  examples from prompts.py) together with the comment.
- Queries 2-10 carry only the short query prompt.
- Query 11 carries the full master prompt again -- and so do queries
  21, 31, ... : after every 10 queries, the next query is a reminder
  query. In other words, queries 1, 11, 21, 31, ... are reminder queries.

The reminder interval is REMIND_EVERY (10). It is a plain constant and can
be passed differently to the constructor when needed.

The actual sending goes through llm_client.chat(), so whichever model is
chosen in llm_config.yaml is the one answering.
"""

import logging
import time

import llm_client
import prompts

logger = logging.getLogger(__name__)

REMIND_EVERY = 10

# Pacing defaults. The conversation itself does not pace unless asked;
# the app passes pacing values from app_config.yaml (delay 3s, retries
# on) so big batches stay under free-tier rate limits. A 429 (rate
# limit) is retried with a growing wait instead of failing the comment
# at once; other errors still fail immediately.
DEFAULT_DELAY_SECONDS = 0
DEFAULT_RATE_LIMIT_RETRIES = 3
DEFAULT_RATE_LIMIT_BACKOFF_SECONDS = 20


class LLMConversation:
    """One conversation with the chosen LLM, with goal reminders built in."""

    def __init__(self, model_key=None, max_phrases=prompts.DEFAULT_MAX_PHRASES,
                 remind_every=REMIND_EVERY, send=None,
                 delay_seconds=DEFAULT_DELAY_SECONDS,
                 rate_limit_retries=DEFAULT_RATE_LIMIT_RETRIES,
                 rate_limit_backoff_seconds=DEFAULT_RATE_LIMIT_BACKOFF_SECONDS,
                 sleep=None):
        self.model_key = model_key
        self.max_phrases = max_phrases
        self.remind_every = remind_every
        # `send` is injectable so tests can run offline; by default it is
        # the real llm_client.chat.
        self._send = send or self._send_with_llm_client
        # Pacing: a pause between calls, and retries with growing waits
        # when the provider answers 429 (rate limit). `sleep` is
        # injectable so tests do not actually wait.
        self.delay_seconds = delay_seconds
        self.rate_limit_retries = rate_limit_retries
        self.rate_limit_backoff_seconds = rate_limit_backoff_seconds
        self._sleep = sleep or time.sleep
        self.queries_sent = 0
        self.reminders_sent = 0
        self.started = False

    def _send_with_llm_client(self, prompt_text):
        return llm_client.chat(prompt_text, model_key=self.model_key)

    # -- conversation lifecycle -------------------------------------------

    def start(self):
        """Start (or restart) the conversation. The next query is query 1
        and will carry the master prompt."""
        self.queries_sent = 0
        self.reminders_sent = 0
        self.started = True
        return self

    # -- the reminder rule --------------------------------------------------

    def is_reminder_query(self, query_number):
        """True for queries 1, 11, 21, ... with the default interval:
        the first query, and the first query after every 10 queries."""
        return (query_number - 1) % self.remind_every == 0

    def next_is_reminder(self):
        """True if the next query to be sent will carry the master prompt."""
        return self.is_reminder_query(self.queries_sent + 1)

    # -- sending queries ----------------------------------------------------

    def ask(self, query_text):
        """Send one raw query, applying the reminder rule.

        On a reminder query the full master prompt is placed in front of
        the query text, so the LLM is reminded of its goal before it
        answers. Returns the LLM's reply text.
        """
        if not self.started:
            self.start()
        query_number = self.queries_sent + 1
        if self.is_reminder_query(query_number):
            full_text = (
                prompts.build_master_prompt(self.max_phrases)
                + "\n\n"
                + query_text
            )
            self.reminders_sent += 1
        else:
            full_text = query_text
        if self.delay_seconds and self.queries_sent > 0:
            logger.debug("Pacing: waiting %ss before the next call", self.delay_seconds)
            self._sleep(self.delay_seconds)
        reply = self._send_with_retries(full_text)
        self.queries_sent = query_number
        return reply

    def _send_with_retries(self, full_text):
        """Send one query. On a 429 rate-limit reply, wait and retry the
        SAME query (backoff: backoff, backoff*2, backoff*4, ...). Any
        other error, or running out of retries, raises as before."""
        wait = self.rate_limit_backoff_seconds
        retries_left = self.rate_limit_retries
        while True:
            try:
                return self._send(full_text)
            except RuntimeError as error:
                if "HTTP 429" not in str(error) or retries_left <= 0:
                    raise
                retries_left -= 1
                logger.warning("Rate limited (429); waiting %ss and retrying "
                               "(%d retries left)", wait, retries_left)
                self._sleep(wait)
                wait *= 2

    def extract(self, comment):
        """Process one comment (one query) and return the LLM's reply text.

        Reminder queries automatically carry the master prompt plus the
        short query; other queries carry only the short query, which
        refers back to the master prompt's JSON shape.
        """
        if not self.started:
            self.start()
        if self.next_is_reminder():
            # ask() will prepend the master prompt; give it just the task.
            query_text = f"Now process this comment:\nComment: {comment}"
        else:
            query_text = prompts.build_query_prompt(comment, self.max_phrases)
        return self.ask(query_text)

    def extract_many(self, comments):
        """Process a list of comments in order, in this one conversation,
        so the every-10-queries reminder rule applies across the batch."""
        return [self.extract(comment) for comment in comments]
