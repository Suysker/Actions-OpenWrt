#!/usr/bin/env python3
"""Check the bounded timer-context rebase without altering TCP changes."""

import pathlib
import subprocess
import tempfile
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from bbr3_patch import adapt_bbr_patch, rebase_timer_context

original = (
    b"--- a/net/ipv4/tcp_timer.c\n+++ b/net/ipv4/tcp_timer.c\n"
    b"@@ -703,6 +703,7 @@ void tcp_write_timer_handler(struct sock\n"
    b" \t\t\t       icsk_timeout(icsk));\n"
    b" \t\treturn;\n \t}\n+\ttcp_rate_check_app_limited(sk);\n"
    b" \ttcp_mstamp_refresh(tcp_sk(sk));\n \tevent = icsk->icsk_pending;\n \n"
)
expected = original.replace(b"-703,6 +703,7", b"-704,5 +704,6").replace(
    b" \t\t\t       icsk_timeout(icsk));\n", b""
)
assert rebase_timer_context(original) == expected
assert rebase_timer_context(expected) == expected
# Refreshed upstream context is already valid and must stay byte-identical.
refreshed = original.replace(b"icsk_timeout(icsk)", b"tcp_timeout_expires(sk)")
assert rebase_timer_context(refreshed) == refreshed
# No version/line-number table; unrelated files and changed semantics stay untouched.
moved = original.replace(b"703", b"812")
assert rebase_timer_context(moved) == expected.replace(b"704", b"813")
for changed in (
    original.replace(b"tcp_timer.c", b"other.c"),
    original.replace(b"+\ttcp_rate_check_app_limited(sk);", b"+\tother(sk);"),
    original.replace(b" \tevent = icsk->icsk_pending;", b" \tevent = other;"),
):
    assert rebase_timer_context(changed) == changed
assert rebase_timer_context(b"unrelated patch\n") == b"unrelated patch\n"
disconnect = (
    b"--- a/net/ipv4/tcp.c\n+++ b/net/ipv4/tcp.c\n"
    b"@@ -3397,6 +3397,7 @@ int tcp_disconnect(struct sock *sk, int flags)\n"
    b" \ttp->rx_opt.dsack = 0;\n \ttp->rx_opt.num_sacks = 0;\n"
    b" \ttp->rcv_ooopack = 0;\n+\ttp->fast_ack_mode = 0;\n"
    b" \n \n \t/* Clean up fastopen related fields */\n"
)
expected_disconnect = (
    b"--- a/net/ipv4/tcp.c\n+++ b/net/ipv4/tcp.c\n"
    b"@@ -3397,3 +3397,4 @@ int tcp_disconnect(struct sock *sk, int flags)\n"
    b" \ttp->rx_opt.dsack = 0;\n \ttp->rx_opt.num_sacks = 0;\n"
    b"+\ttp->fast_ack_mode = 0;\n \ttp->rcv_ooopack = 0;\n"
)
assert adapt_bbr_patch(disconnect + original) == expected_disconnect + expected
assert adapt_bbr_patch(expected_disconnect) == expected_disconnect
for field in (
    disconnect.replace(b"tcp_disconnect", b"other_function"),
    disconnect.replace(b"fast_ack_mode = 0", b"fast_ack_mode = 1"),
    disconnect.replace(b"Clean up fastopen", b"More than fastopen"),
):
    assert adapt_bbr_patch(field) == field
# The provider adds one file-scope ECN helper, independent of adjacent RTO
# calculations. Test both layouts and require all added C source bytes to match.
header = b"--- a/include/net/tcp.h\n+++ b/include/net/tcp.h\n"
old_left = b"\treturn usecs_to_jiffies((tp->srtt_us >> 3) + tp->rttvar_us);\n"
old_right = b"\tu64 timeout = (u64)req->timeout << req->num_timeout;\n"
sig = b"static inline unsigned long tcp_reqsk_timeout(struct request_sock *req)\n"
helper = (
    b"static inline void tcp_set_ecn_low_from_dst(struct sock *sk,\n"
    b"\t\t\t\t\t    const struct dst_entry *dst)\n{\n"
    b"\tstruct tcp_sock *tp = tcp_sk(sk);\n\n"
    b"\tif (dst_feature(dst, RTAX_FEATURE_ECN_LOW))\n"
    b"\t\ttp->ecn_flags |= TCP_ECN_LOW;\n}\n\n"
)
ecn = (header + b"@@ -838,6 +839,15 @@ static inline u32 __tcp_set_rto(const st\n"
       + b" " + old_left + b" }\n \n"
       + b"".join(b"+" + line for line in helper.splitlines(keepends=True))
       + b" " + sig + b" {\n " + old_right)
fixed = adapt_bbr_patch(ecn)
assert fixed != ecn and adapt_bbr_patch(fixed) == fixed
for changed in (ecn.replace(b"include/net/tcp.h", b"include/net/other.h"),
                ecn.replace(b"tp->ecn_flags |=", b"tp->ecn_flags &="),
                ecn.replace(old_left, b"\treturn 1;\n")):
    assert adapt_bbr_patch(changed) == changed
# Multiple file headers: changing a similarly named hunk in a later file is forbidden.
other = ecn.replace(b"include/net/tcp.h", b"include/net/other.h")
assert adapt_bbr_patch(ecn + other) == fixed + other
with tempfile.TemporaryDirectory() as temp:
    root = pathlib.Path(temp)
    target = root / "include/net/tcp.h"
    target.parent.mkdir(parents=True)
    for left, right in ((old_left, old_right),
                        (b"\treturn max(rto, 1U);\n}\n\n"
                         b"static inline unsigned long tcp_reqsk_timeout_sk(void)\n{\n"
                         b"\treturn timeout;\n", b"\treturn tcp_reqsk_timeout_sk();\n")):
        source = b"static int preceding(void)\n{\n" + left + b"}\n\n" + sig + b"{\n" + right + b"}\n"
        target.write_bytes(source)
        subprocess.run(["git", "apply", "--check", "-"], input=fixed, cwd=root, check=True)
        subprocess.run(["git", "apply", "-"], input=fixed, cwd=root, check=True)
        assert target.read_bytes() == source.replace(sig, helper + sig)
print("BBRv3 bounded patch context tests passed.")
