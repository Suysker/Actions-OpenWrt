"""Bounded context adaptations of upstream BBRv3 patches."""

import re


# Linux 6.12.122 added rcv_collapse_credit immediately after rcv_ooopack.
# Anchor fast_ack_mode between the preceding resets of independent fields;
# both kernels still reset the same fields before Fast Open cleanup.
_DISCONNECT_HUNK = re.compile(
    rb"(--- a/net/ipv4/tcp\.c\n\+\+\+ b/net/ipv4/tcp\.c\n)"
    rb"@@ -(\d+),6 \+(\d+),7 @@ (int tcp_disconnect\(struct sock \*sk, int flags\)\n)"
    rb"( \ttp->rx_opt\.dsack = 0;\n \ttp->rx_opt\.num_sacks = 0;\n)"
    rb"( \ttp->rcv_ooopack = 0;\n)(\+\ttp->fast_ack_mode = 0;\n)"
    rb" \n \n \t/\* Clean up fastopen related fields \*/\n"
)


# Stable changed both adjacent RTO implementations. The ECN helper is an
# independent file-scope definition: place it before tcp_reqsk_timeout(),
# retaining that full signature, the opening brace, and the preceding boundary.
# Match the complete provider addition; never move or rewrite kernel code.
_ECN_HUNK = re.compile(
    rb"(?m)^@@ -(\d+),6 \+(\d+),15 @@( static inline u32 __tcp_set_rto[^\n]*\n)"
    rb" \treturn usecs_to_jiffies\(\(tp->srtt_us >> 3\) \+ tp->rttvar_us\);\n"
    rb"( }\n \n"
    rb"\+static inline void tcp_set_ecn_low_from_dst\(struct sock \*sk,\n"
    rb"\+[\t ]+const struct dst_entry \*dst\)\n\+\{\n"
    rb"\+\tstruct tcp_sock \*tp = tcp_sk\(sk\);\n\+\n"
    rb"\+\tif \(dst_feature\(dst, RTAX_FEATURE_ECN_LOW\)\)\n"
    rb"\+\t\ttp->ecn_flags \|= TCP_ECN_LOW;\n\+}\n\+\n"
    rb" static inline unsigned long tcp_reqsk_timeout\(struct request_sock \*req\)\n \{\n)"
    rb" \tu64 timeout = \(u64\)req->timeout << req->num_timeout;\n"
)


# New stable kernels initialize the active CA state between declarations and
# the route lookup. Keep that initialization, the exact provider call, and the
# complete receiving lookup block; never transplant a kernel state change.
_CA_OPENREQ = re.compile(
    rb"(--- a/net/ipv4/tcp_minisocks\.c\n\+\+\+ b/net/ipv4/tcp_minisocks\.c\n)"
    rb"@@ -(\d+),6 \+(\d+),8 @@( void tcp_ca_openreq_child\(struct sock \*s[^\n]*\n)"
    rb" \tu32 ca_key = dst_metric\(dst, RTAX_CC_ALGO\);\n \tbool ca_got_dst = false;\n"
    rb"( \n\+\ttcp_set_ecn_low_from_dst\(sk, dst\);\n\+\n"
    rb" \tif \(ca_key != TCP_CA_UNSPEC\) \{\n \t\tconst struct tcp_congestion_ops \*ca;\n \n)"
)


def _rebase_ecn_context(payload: bytes) -> bytes:
    def replace(match: re.Match[bytes]) -> bytes:
        header = f"@@ -{int(match[1]) + 1},4 +{int(match[2]) + 1},13 @@".encode("ascii")
        return header + match[3] + match[4]

    parts = re.split(rb"(?m)(?=^--- (?:[ab]/|/dev/null$))", payload)
    return b"".join(
        _ECN_HUNK.sub(replace, part)
        if part.startswith(b"--- a/include/net/tcp.h\n+++ b/include/net/tcp.h\n")
        else part for part in parts
    )


def adapt_bbr_patch(payload: bytes) -> bytes:
    def disconnect(match: re.Match[bytes]) -> bytes:
        header = f"@@ -{int(match[2])},3 +{int(match[3])},4 @@ ".encode("ascii")
        return match[1] + header + match[4] + match[5] + match[7] + match[6]

    def ca_openreq(match: re.Match[bytes]) -> bytes:
        header = f"@@ -{int(match[2]) + 2},4 +{int(match[3]) + 2},6 @@".encode("ascii")
        return match[1] + header + match[4] + match[5]

    return _rebase_ecn_context(_CA_OPENREQ.sub(ca_openreq, _DISCONNECT_HUNK.sub(disconnect, payload)))
