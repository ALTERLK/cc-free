"""One-off: what do the engine's requests look like across tool rounds, an interrupted turn and a new prompt?"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import Stack  # noqa: E402

with Stack("shape") as st:
    e = st.engine(name="shape")
    e.init()
    W = st.work
    e.run_turn("[[seq: bash:echo one ;; read:%s]]" % os.path.join(W, "nope.txt"), timeout=60)
    start = e.user("[[write: %s|x]]" % os.path.join(W, "w.txt"))
    _, ask = e.wait_ask(start, 30)
    e.control("interrupt")
    e.wait_result(start, 20)
    e.run_turn("plain follow-up prompt", timeout=40)
    for i, q in enumerate(st.fake.main_requests()):
        print("--- main request %d  roles=%s" % (i, q["roles"]))
        for role, tc, txt in q["shape"]:
            print("   %-9s tool_calls=%-5s %s" % (role, tc, txt[:90]))
    e.close()
