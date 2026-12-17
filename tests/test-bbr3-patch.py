#!/usr/bin/env python3
"""Check the bounded timer-context rebase without altering TCP changes."""

import pathlib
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
print("BBRv3 bounded patch context tests passed.")
