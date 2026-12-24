#!/usr/bin/env python3
"""Check the bounded provider context adaptations without altering TCP changes."""

import pathlib
import subprocess
import tempfile
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from bbr3_patch import adapt_bbr_patch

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
assert adapt_bbr_patch(disconnect) == expected_disconnect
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
ms_header = b"--- a/net/ipv4/tcp_minisocks.c\n+++ b/net/ipv4/tcp_minisocks.c\n"
ms_function = b"void tcp_ca_openreq_child(struct sock *sk, const struct dst_entry *dst)\n"
ms_left = b"\tu32 ca_key = dst_metric(dst, RTAX_CC_ALGO);\n\tbool ca_got_dst = false;\n"
ms_right = b"\tif (ca_key != TCP_CA_UNSPEC) {\n\t\tconst struct tcp_congestion_ops *ca;\n\n"
ms_add = b"\ttcp_set_ecn_low_from_dst(sk, dst);\n\n"
pref = lambda mark, value: b"".join(mark + line for line in value.splitlines(keepends=True))
ms_patch = (ms_header + b"@@ -500,6 +500,8 @@ " + ms_function + pref(b" ", ms_left+b"\n")
            + pref(b"+", ms_add) + pref(b" ", ms_right))
ms_fixed = adapt_bbr_patch(ms_patch)
assert ms_patch != ms_fixed and adapt_bbr_patch(ms_fixed) == ms_fixed
for changed in (ms_patch.replace(b"tcp_minisocks.c", b"unrelated.c"),
                ms_patch.replace(b"from_dst(sk, dst)", b"from_dst(sk, foo)"),
                ms_patch.replace(b"tcp_ca_openreq_child", b"unrelated")):
    assert adapt_bbr_patch(changed) == changed
with tempfile.TemporaryDirectory() as temp:
    root = pathlib.Path(temp)
    target = root / "net/ipv4/tcp_minisocks.c"
    target.parent.mkdir(parents=True)
    for initialized in (b"", b"\ticsk->icsk_ca_initialized = 0;\n\n"):
        prefix = ms_function + b"{\n" + ms_left + b"\n" + initialized
        target.write_bytes(prefix + ms_right)
        subprocess.run(["git", "apply", "-"], input=ms_fixed, cwd=root, check=True)
        assert target.read_bytes() == prefix + ms_add + ms_right

print("BBRv3 bounded patch context tests passed.")
