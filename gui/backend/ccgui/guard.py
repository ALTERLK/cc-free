"""降级策略：一轮里的退出条件，不让模型盲目重试。

Per turn (reset at every result):
- the same call (tool + exact input) failing SAME_FAIL times in a row, with nothing but read-only look-ups in between,
  stops the turn: the model is retrying blindly. A failing test run between edits is normal work and does not count.
- the same call denied SAME_DENY times (by the user, by the policy, or by the engine's own deny rules) stops the turn.
- after AUTO_CAP automatic allows in one turn, the rest of the turn is asked about card by card again.
- the auto-mode judge (autojudge.py, DESIGN 9t): after JUDGE_STREAK blocks in a row, or JUDGE_TOTAL in one turn, the next
  block becomes a card instead (like Claude Code's auto mode: the person decides once the model keeps hitting the wall).
What to do about it is the session's job (notice + interrupt); this class only counts."""
import json

READ_ONLY = frozenset(("Read", "Glob", "Grep", "LS", "TodoWrite", "TodoRead", "NotebookRead", "WebSearch", "ToolSearch",
                       "TaskOutput", "BashOutput",
                       "TaskCreate", "TaskUpdate", "TaskList", "TaskGet"))     # (2.1.328's task list: bookkeeping, not an attempt)


class LoopGuard:
    SAME_FAIL = 3
    SAME_DENY = 3
    AUTO_CAP = 200
    JUDGE_STREAK = 3
    JUDGE_TOTAL = 20

    def __init__(self):
        self.reset()

    def reset(self):
        self.calls = {}                  # tool_use_id -> (name, key)
        self.streak_key, self.streak = None, 0
        self.denies = {}
        self.autos = 0
        self.capped = False
        self.judge_streak = 0
        self.judge_blocks = 0

    @staticmethod
    def key(name, inp):
        try:
            return json.dumps([name, inp], sort_keys=True, ensure_ascii=False, default=str)[:8000]
        except (TypeError, ValueError):
            return repr((name, inp))[:8000]

    def on_tool(self, tool_id, name, inp):
        if tool_id:
            self.calls[tool_id] = (name, self.key(name, inp))

    def on_result(self, tool_id, ok):
        """A tool finished. Returns a reason (Chinese text) when the turn should be stopped, else None."""
        name, k = self.calls.pop(tool_id, (None, None))
        if k is None or name in READ_ONLY:
            return None
        if ok:
            self.streak_key, self.streak = None, 0
            return None
        if k == self.streak_key:
            self.streak += 1
        else:
            self.streak_key, self.streak = k, 1
        if self.streak >= self.SAME_FAIL:
            self.streak_key, self.streak = None, 0
            return "同一个操作（%s）连续失败了 %d 次，再试也没用，已停下这一轮。可以换个说法或给些提示再继续。" % (
                name or "工具", self.SAME_FAIL)
        return None

    def on_deny(self, name, inp):
        k = self.key(name, inp)
        self.denies[k] = self.denies.get(k, 0) + 1
        if self.denies[k] >= self.SAME_DENY:
            self.denies[k] = 0
            return "同一个被拒绝的操作（%s）被反复请求了 %d 次，已停下这一轮。" % (name or "工具", self.SAME_DENY)
        return None

    def judge_allowed(self):
        self.judge_streak = 0

    def judge_block(self):
        """The judge said block. True: send the block to the model; False: over the limit, ask the person instead."""
        if self.judge_streak >= self.JUDGE_STREAK - 1 or self.judge_blocks >= self.JUDGE_TOTAL - 1:
            self.judge_streak = 0
            return False
        self.judge_streak += 1
        self.judge_blocks += 1
        return True

    def allow_auto(self):
        """Count one automatic allow. False once the turn is over the cap (then ask instead)."""
        if self.autos >= self.AUTO_CAP:
            return False
        self.autos += 1
        return True
