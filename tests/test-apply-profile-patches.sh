#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

seed="$tmpdir/r4s.seed"
x86_seed="$tmpdir/x86.seed"
bash "$repo_root/scripts/render-profile.sh" config r4s "$seed"
bash "$repo_root/scripts/render-profile.sh" config x86-n5105-pve "$x86_seed"
lock_dir="$tmpdir/source-input"
openwrt="$tmpdir/openwrt"
mkdir -p "$lock_dir/bbr3/6.12" \
  "$openwrt/target/linux/rockchip" \
  "$openwrt/target/linux/generic/backport-6.12" \
  "$openwrt/target/linux/generic/hack-6.12" \
  "$openwrt/feeds/passwall/luci-app-passwall/root/usr/share/passwall" \
  "$openwrt/feeds/packages/net/smartdns" \
  "$openwrt/feeds/kenzo/luci-app-adguardhome/root/etc/init.d" \
  "$openwrt/package/network/config/firewall/files" \
  "$openwrt/package/network/services/dnsmasq/files" \
  "$openwrt/package/libs/libsepol" \
  "$openwrt/feeds/sbwml/luci-app-mosdns/root/etc/config" \
  "$openwrt/feeds/small/tcping" \
  "$openwrt/include" \
  "$openwrt/scripts/openwrt-sbom" \
  "$openwrt/package/kernel/linux/modules"

cat > "$lock_dir/bbr3/6.12/0001-bbrv3.patch" <<'PATCH'
diff --git a/net/ipv4/tcp_bbr.c b/net/ipv4/tcp_bbr.c
--- a/net/ipv4/tcp_bbr.c
+++ b/net/ipv4/tcp_bbr.c
@@ -1,0 +1,3 @@
+#define BBR_VERSION 3
+MODULE_VERSION(__stringify(BBR_VERSION));
+.name = "bbr",
PATCH

patch_sha="$(sha256sum "$lock_dir/bbr3/6.12/0001-bbrv3.patch" | awk '{print $1}')"
python3 - "$lock_dir/source-lock.json" "$patch_sha" "$repo_root" <<'PY'
import json
import pathlib
import sys

output, patch_sha, repo_root_s = sys.argv[1:]
repo_root = pathlib.Path(repo_root_s)
sys.path.insert(0, str(repo_root / "tests"))
from source_lock_fixtures import current_source_overlays, current_source_upstreams

feeds = {}
feed_order = 0
for raw in (repo_root / "feeds.custom.conf").read_text(
    encoding="utf-8"
).splitlines():
    line = raw.split("#", 1)[0].strip()
    if not line:
        continue
    feed_type, name, spec = line.split()
    url, separator, requested_ref = spec.rpartition(";")
    if not separator:
        url, requested_ref = spec, "HEAD"
    feeds[name] = {
        "type": feed_type,
        "url": url,
        "requested_ref": requested_ref,
        "resolved_ref": (
            f"refs/heads/{requested_ref}"
            if requested_ref != "HEAD"
            else "refs/heads/master"
        ),
        "commit": f"{feed_order + 1:x}" * 40,
        "origin": "custom",
        "order": feed_order,
    }
    feed_order += 1
origin_commit = "9" * 40
origin_path = "6.12/bbr3.patch"
lock = {
    "schema": 5,
    "resolved_at": "2026-01-01T00:00:00Z",
    "repository_commit": "1" * 40,
    "openwrt": {"commit": "2" * 40},
    "feeds": feeds,
    "source_overlays": current_source_overlays(repo_root),
    "upstream_artifacts": {
        "haproxy": {
            "policy": "latest-lts",
            "branch": "3.4",
            "version": "3.4.2",
            "url": "https://www.haproxy.org/download/3.4/src/haproxy-3.4.2.tar.gz",
            "sha256": "a" * 64,
        },
        "adguardhome": {
            "policy": "latest-stable",
            "version": "0.107.78",
            "tag": "v0.107.78",
            "tag_commit": "a" * 40,
            "source": {
                "url": "https://codeload.github.com/AdguardTeam/AdGuardHome/tar.gz/refs/tags/v0.107.78?",
                "sha256": "b" * 64,
            },
            "frontend": {
                "url": "https://github.com/AdguardTeam/AdGuardHome/releases/download/v0.107.78/AdGuardHome_frontend.tar.gz",
                "sha256": "c" * 64,
            },
        },
        "geoip": {
            "policy": "latest-stable",
            "tag": "202601010001",
            "url": "https://github.com/Loyalsoldier/geoip/releases/download/202601010001/geoip.dat",
            "sha256": "d" * 64,
        },
        "geosite": {
            "policy": "latest-stable",
            "tag": "202601010002",
            "url": "https://github.com/Loyalsoldier/v2ray-rules-dat/releases/download/202601010002/geosite.dat",
            "sha256": "f" * 64,
        },
    },
    "profiles": {
        "r4s": {
            "kernel_target": "rockchip",
            "kernel_channel": "stable",
            "kernel_series": "6.12",
            "kernel_version": "6.12.100",
            "kernel_source_sha256": "3" * 64,
            "target_check_regex": "^CONFIG_TARGET_rockchip=y$",
            "image_pattern": "*sysupgrade.img.gz",
        }
    },
    "kernel_features": {
        "bbr3": {
            "algorithm": {
                "requested_ref": "v3",
                "commit": "6" * 40,
                "module_version": 3,
                "runtime_name": "bbr",
            },
            "profile_kernel_series": {"r4s": "6.12"},
            "ports": {
                "6.12": {
                    "provider": "fixture-single",
                    "origin_url": "https://github.com/example/ports.git",
                    "origin_ref": "main",
                    "origin_commit": origin_commit,
                    "install_directory": "hack-6.12",
                    "version": "6.12.100",
                    "source_sha256": "3" * 64,
                    "patches": [
                        {
                            "order": 1,
                            "origin_path": origin_path,
                            "raw_url": f"https://raw.githubusercontent.com/example/ports/{origin_commit}/{origin_path}",
                            "sha256": patch_sha,
                            "artifact_path": "bbr3/6.12/0001-bbrv3.patch",
                            "install_name": "995-bbrv3.patch",
                        }
                    ],
                }
            },
        }
    },
    "profile_digests": {"r4s": "sha256:" + "7" * 64},
    "patch_digest": "sha256:" + "8" * 64,
}
lock["upstream_artifacts"].update(current_source_upstreams(repo_root))
with open(output, "w", encoding="utf-8") as handle:
    json.dump(lock, handle, indent=2, sort_keys=True)
    handle.write("\n")
PY

git -C "$openwrt" init -q
git -C "$openwrt/feeds/passwall" init -q
git -C "$openwrt/feeds/kenzo" init -q
git -C "$openwrt/feeds/packages" init -q
printf 'KERNEL_PATCHVER:=6.12\n' > "$openwrt/target/linux/rockchip/Makefile"
cat > "$openwrt/package/libs/libsepol/Makefile" <<'EOF'
include $(TOPDIR)/rules.mk
PKG_NAME:=libsepol
include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/host-build.mk
EOF
cp "$openwrt/package/libs/libsepol/Makefile" "$tmpdir/libsepol.mk.orig"
cat > "$openwrt/feeds/sbwml/luci-app-mosdns/root/etc/config/mosdns" <<'EOF'
config mosdns 'config'
	option geoip_type 'geoip-only-cn-private'
EOF
cat > "$openwrt/package/network/services/dnsmasq/files/dnsmasq.init" <<'EOF'
append_addnhosts() {
	ismounted "$1" || append EXTRA_MOUNT "$1"
	xappend "--addn-hosts=$1"
}

append_bogusnxdomain() {
	xappend "--bogus-nxdomain=$1"
}

dnsmasq_start()
{
	if [ "$ignore_hosts_dir" = "1" ]; then
		xappend "--addn-hosts=$HOSTFILE"
		append EXTRA_MOUNT "$HOSTFILE"
	else
		xappend "--addn-hosts=$HOSTFILE_DIR"
		append EXTRA_MOUNT "$HOSTFILE_DIR"
	fi
	config_list_foreach "$cfg" "addnhosts" append_addnhosts
	config_list_foreach "$cfg" "bogusnxdomain" append_bogusnxdomain
	append_parm "$cfg" "leasefile" "--dhcp-leasefile" "/tmp/dhcp.leases"
	append_parm "$cfg" "serversfile" "--servers-file"
}
EOF
cat > "$openwrt/feeds/passwall/luci-app-passwall/root/usr/share/passwall/app.sh" <<'EOF'
run_ipt2socks() {
	local flag tcp_tproxy local_port socks_address socks_port socks_username socks_password log_file param
	for param in "$@"; do
		case "$param" in
			flag=*) flag="${param#*=}" ;;
			tcp_tproxy=*) tcp_tproxy="${param#*=}" ;;
			local_port=*) local_port="${param#*=}" ;;
			socks_address=*) socks_address="${param#*=}" ;;
			socks_port=*) socks_port="${param#*=}" ;;
			socks_username=*) socks_username="${param#*=}" ;;
			socks_password=*) socks_password="${param#*=}" ;;
			log_file=*) log_file="${param#*=}" ;;
		esac
	done
	[ -n "$log_file" ] || log_file="/dev/null"
	socks_address=$(get_host_ip "ipv4" "$socks_address")
	set -- -o 60 -n 65535 -v
	[ -n "$socks_username" ] && [ -n "$socks_password" ] && set -- "$@" -a "$socks_username" -k "$socks_password"
	[ -n "$tcp_tproxy" ] || set -- "$@" -R
	flag="${flag}_TCP_UDP"
	ln_run "$(first_type ipt2socks)" "ipt2socks_${flag}" "$log_file" -l "$local_port" -b 0.0.0.0 -B :: -s "$socks_address" -p "$socks_port" "$@"
}

run_singbox() {
	:
}

start_dns() {
	if [ "$RUN_NEW_DNSMASQ" = "0" ]; then
		lua $APP_PATH/helper_dnsmasq.lua add_rule -FLAG "default" -TMP_DNSMASQ_PATH ${GLOBAL_DNSMASQ_CONF_PATH} -DNSMASQ_CONF_FILE ${GLOBAL_DNSMASQ_CONF} \
			-DEFAULT_DNS ${DEFAULT_DNS} -LOCAL_DNS ${LOCAL_DNS} -TUN_DNS ${DNSMASQ_TUN_DNS} \
			-USE_DEFAULT_DNS "${USE_DEFAULT_DNS:-direct}" -CHINADNS_DNS ${china_ng_listen:-0} \
			-USE_DIRECT_LIST "${USE_DIRECT_LIST}" -USE_PROXY_LIST "${USE_PROXY_LIST}" -USE_BLOCK_LIST "${USE_BLOCK_LIST}" -USE_GFW_LIST "${USE_GFW_LIST}" -CHN_LIST "${CHN_LIST}" \
			-NODE ${NODE} -DEFAULT_PROXY_MODE ${TCP_PROXY_MODE} -NO_PROXY_IPV6 ${DNSMASQ_FILTER_PROXY_IPV6:-0} -NFTFLAG ${nftflag:-0} \
			-NO_LOGIC_LOG ${NO_LOGIC_LOG:-0}
		uci -q delete dhcp.@dnsmasq[0].min_cache_ttl
		uci -q add_list dhcp.@dnsmasq[0].addnmount=${GLOBAL_DNSMASQ_CONF_PATH}
		uci -q commit dhcp
		lua $APP_PATH/helper_dnsmasq.lua logic_restart -LOG 1
	elif [ "${DNS_SHUNT}" = "smartdns" ]; then
		# SmartDNS reads DHCP leases itself; no forwarding dnsmasq instance is needed.
		:
	fi
}

stop() {
	unset XRAY_LOCATION_ASSET
	unset SS_SYSTEM_DNS_RESOLVER_FORCE_BUILTIN
	stop_crontab "$1"
	rm -rf $GLOBAL_DNSMASQ_CONF
	rm -rf $GLOBAL_DNSMASQ_CONF_PATH
	[ "1" = "1" ] && {
		#restore logic
		bak_dnsmasq_dns_redirect=$(config_n_get @global[0] dnsmasq_dns_redirect)
		[ -n "${bak_dnsmasq_dns_redirect}" ] && {
			uci -q set dhcp.@dnsmasq[0].dns_redirect="${bak_dnsmasq_dns_redirect}"
			uci -q commit dhcp
			uci -q delete ${CONFIG}.@global[0].dnsmasq_dns_redirect
			uci -q commit ${CONFIG}
		}
		if [ -z "${ACL_default_dns_port}" ] || [ -n "${bak_dnsmasq_dns_redirect}" ]; then
			uci -q del_list dhcp.@dnsmasq[0].addnmount="${GLOBAL_DNSMASQ_CONF_PATH}"
			uci -q commit dhcp
			# 重启前后都由全局代理使用系统 dnsmasq 时，交给 start_dns() 加载新配置。
			# 单独停服、禁用全局代理、切换模式或启动失败时，由 stop() 恢复系统 DNS。
			local restart_dnsmasq=1
			if [ "${PASSWALL_RESTART:-0}" = "1" ] && [ "$ENABLED_DEFAULT_ACL" = "1" ] && [ -z "$ACL_default_dns_port" ] &&
			   [ "$(config_n_get @global[0] enabled 0)" = "1" ] && [ "$(config_n_get @global[0] dns_redirect 1)" = "0" ]; then
				local next_node=$(config_n_get @global[0] node)
				if [ -n "$next_node" ]; then
					case "$(config_get_type "$next_node")" in
						nodes|socks) restart_dnsmasq=0 ;;
					esac
				fi
			fi
			[ "$restart_dnsmasq" = "1" ] && lua $APP_PATH/helper_dnsmasq.lua restart -LOG 0
		fi
		[ -n "${bak_bridge_nf_ipt}" ] && sysctl -w net.bridge.bridge-nf-call-iptables=${bak_bridge_nf_ipt} >/dev/null 2>&1
		[ -n "${bak_bridge_nf_ip6t}" ] && sysctl -w net.bridge.bridge-nf-call-ip6tables=${bak_bridge_nf_ip6t} >/dev/null 2>&1
	}
}
EOF
git -C "$openwrt/feeds/passwall" add luci-app-passwall/root/usr/share/passwall/app.sh
git -C "$openwrt/feeds/passwall" \
  -c user.name=fixture -c user.email=fixture@example.invalid \
  commit -qm 'fixture PassWall source'
cat > "$openwrt/feeds/kenzo/luci-app-adguardhome/root/etc/init.d/AdGuardHome" <<'EOF'
set_iptable()
{
	local ipv6_server="$1"
	local tcp_server="$2"

	uci -q batch <<-EOF >/dev/null 2>&1
	delete firewall.AdGuardHome
	set firewall.AdGuardHome=include
	set firewall.AdGuardHome.type=script
	set firewall.AdGuardHome.path=/usr/share/AdGuardHome/firewall.start
	set firewall.AdGuardHome.reload=1
	commit firewall
	EOF

	local IPS="$(ip -4 addr show | grep inet | grep -v ':' | grep -v '127.0.0.1' | awk '{print $2}' | cut -d'/' -f1)"
	for IP in $IPS; do
		[ -z "$IP" ] && continue
		iptables -t nat -I PREROUTING -p udp -d "$IP" --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1
		[ "$tcp_server" = "1" ] && iptables -t nat -I PREROUTING -p tcp -d "$IP" --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1
	done

	[ "$ipv6_server" = "0" ] && return

	IPS="$(ip -6 addr show | grep inet6 | grep -v 'fe80::' | grep -v '::1' | grep 'Global' | awk '{print $2}' | cut -d'/' -f1)"
	for IP in $IPS; do
		[ -z "$IP" ] && continue
		ip6tables -t nat -I PREROUTING -p udp -d "$IP" --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1
		[ "$tcp_server" = "1" ] && ip6tables -t nat -I PREROUTING -p tcp -d "$IP" --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1
	done
}

clear_iptable()
{
	uci -q batch <<-EOF >/dev/null 2>&1
	delete firewall.AdGuardHome
	commit firewall
	EOF

	local OLD_PORT="$1"
	local ipv6_server="$2"
	local IPS="$(ip -4 addr show | grep inet | grep -v ':' | grep -v '127.0.0.1' | awk '{print $2}' | cut -d'/' -f1)"
	for IP in $IPS; do
		[ -z "$IP" ] && continue
		iptables -t nat -D PREROUTING -p udp -d "$IP" --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1
		iptables -t nat -D PREROUTING -p tcp -d "$IP" --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1
	done

	[ "$ipv6_server" = "0" ] && return
	echo "warn ip6tables nat mod is needed"
	IPS="$(ip -6 addr show | grep inet6 | grep -v 'fe80::' | grep -v '::1' | grep 'Global' | awk '{print $2}' | cut -d'/' -f1)"
	for IP in $IPS; do
		[ -z "$IP" ] && continue
		ip6tables -t nat -D PREROUTING -p udp -d "$IP" --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1
		ip6tables -t nat -D PREROUTING -p tcp -d "$IP" --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1
	done
}

service_triggers() {
	procd_add_reload_trigger "$CONFIGURATION"
	[ "$(uci get AdGuardHome.AdGuardHome.redirect 2>/dev/null)" = "redirect" ] && procd_add_reload_trigger firewall
}

_do_redirect()
{
	local section="$CONFIGURATION"
	ipv6_server=1
	tcp_server=0
	local enabled="$1"

	if [ "$enabled" = "1" ]; then
		:
	fi
}
EOF
git -C "$openwrt/feeds/kenzo" add \
  luci-app-adguardhome/root/etc/init.d/AdGuardHome
git -C "$openwrt/feeds/kenzo" \
  -c user.name=fixture -c user.email=fixture@example.invalid \
  commit -qm 'fixture Kenzo source'
cat > "$openwrt/feeds/small/tcping/Makefile" <<'EOF'
include $(TOPDIR)/rules.mk
PKG_NAME:=tcping
include $(INCLUDE_DIR)/package.mk

define Build/Compile
	$(MAKE) -C $(PKG_BUILD_DIR) CC="$(TARGET_CC)" CFLAGS="$(TARGET_CFLAGS) -Wall" LDFLAGS="$(TARGET_LDFLAGS)"
endef
EOF
cat > "$openwrt/include/image.mk" <<'EOF'
define Image/Manifest
	@echo fixture-manifest
endef
EOF
python3 - "$repo_root/profiles/common/source-compatibility.json" "$openwrt" <<'PY'
import json
import pathlib
import sys

policy = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
root = pathlib.Path(sys.argv[2])
rule = next(item for item in policy["rules"] if item["id"] == "image-cyclonedx-sbom")
for required_file in rule["required_files"]:
    path = root / required_file["path"]
    path.write_text("\n".join(required_file["contains"]) + "\n", encoding="utf-8")
    path.chmod(0o755 if required_file["executable"] else 0o644)
PY
cat > "$openwrt/package/kernel/linux/modules/netsupport.mk" <<'EOF'
define KernelPackage/tcp-bbr
FILES:=$(LINUX_DIR)/net/ipv4/tcp_bbr.ko
AUTOLOAD:=$(call AutoProbe,tcp_bbr)
define KernelPackage/sched
FILES:=$(LINUX_DIR)/net/sched/sch_fq.ko
EOF
cat > "$openwrt/package/kernel/linux/modules/other.mk" <<'EOF'
define KernelPackage/zram/config
  if PACKAGE_kmod-zram
    if LINUX_6_12
        config KERNEL_ZRAM_BACKEND_LZO
                bool "lzo and lzo-rle compression support"

        config KERNEL_ZRAM_BACKEND_LZ4
                bool "lz4 compression support"

    endif
    choice
      prompt "ZRAM Default compressor"
    endchoice
  endif
endef
EOF

report="$tmpdir/patch-report.txt"
firewall_files="$openwrt/package/network/config/firewall/files"
cat > "$firewall_files/firewall.config" <<'EOF'
config defaults
	option synflood_protect	1
	option input		ACCEPT
	option output		ACCEPT
	option forward		REJECT
	option fullcone		0
# Uncomment this line to disable ipv6 rules
#	option disable_ipv6	1
EOF
cat > "$firewall_files/firewall.init" <<'EOF'
#!/bin/sh /etc/rc.common
restart() {
	unset_lock
	set_lock
	fw3 restart
	unset_lock
}

start_service() {
	set_lock
	fw3 ${QUIET} start
	unset_lock
}

stop_service() {
	fw3 flush
	unset_lock
}

reload_service() {
  unset_lock
  set_lock
	reload_config firewall
	fw3 reload
	unset_lock
}

boot() {
	# Be silent on boot, firewall might be started by hotplug already,
	# so don't complain in syslog.
	QUIET=-q
	start
}
EOF
bash "$repo_root/scripts/apply-profile-patches.sh" \
  r4s "$openwrt" "$lock_dir/source-lock.json" "$report" "$seed"

FW_INIT="$firewall_files/firewall.init" bash <<'SH'
set -eu
source "$FW_INIT"
calls=()
QUIET=-q
cca=bbr
module_version=3
fw_status=0
sysctl_status=0
set_lock() { calls+=(lock); }
unset_lock() { calls+=(unlock); }
reload_config() { calls+=("read:$*"); }
fw3() { calls+=("fw3:$*"); return "$fw_status"; }
uci() { [ -n "$cca" ] && printf '%s\n' "$cca"; }
cat() { [ "$1" = /sys/module/tcp_bbr/version ] && printf '%s\n' "$module_version"; }
sysctl() { calls+=("sysctl:${*: -1}"); return "$sysctl_status"; }
assert_calls() {
  [ "${calls[*]}" = "$*" ] || { printf 'Unexpected FW3 calls: %s\n' "${calls[*]}" >&2; exit 1; }
  calls=()
}
start_service
assert_calls lock 'fw3:-q start' sysctl:net.ipv4.tcp_congestion_control=bbr unlock
cca=reno
reload_service
assert_calls unlock lock read:firewall fw3:reload sysctl:net.ipv4.tcp_congestion_control=reno unlock
cca=
restart
assert_calls unlock lock fw3:restart unlock
cca=bbr
fw_status=9
status=0
reload_service || status=$?
[ "$status" -eq 9 ]
assert_calls unlock lock read:firewall fw3:reload unlock
fw_status=0
module_version=1
start_service
assert_calls lock 'fw3:-q start' sysctl:net.ipv4.tcp_congestion_control=bbr unlock
cca=cubic
sysctl_status=7
status=0
restart || status=$?
[ "$status" -eq 7 ]
assert_calls unlock lock fw3:restart sysctl:net.ipv4.tcp_congestion_control=cubic unlock
SH
grep -Eq '^[[:space:]]*option flow_offloading[[:space:]]+1$' "$firewall_files/firewall.config"
grep -Eq '^[[:space:]]*option flow_offloading_hw[[:space:]]+0$' "$firewall_files/firewall.config"
grep -Eq '^[[:space:]]*option tcpcca[[:space:]]+bbr$' "$firewall_files/firewall.config"
grep -Eq '^[[:space:]]*option fullcone[[:space:]]+1$' "$firewall_files/firewall.config"

[ "$(sha256sum "$openwrt/target/linux/generic/hack-6.12/995-bbrv3.patch" | awk '{print $1}')" = "$patch_sha" ]
module_version_patch="$openwrt/target/linux/generic/hack-6.12/996-bbrv3-module-version.patch"
[ -f "$module_version_patch" ]
[ "$(sha256sum "$module_version_patch" | awk '{print $1}')" = "$(
  sha256sum "$repo_root/patchsets/common/kernel/bbr3-module-version.patch" | awk '{print $1}'
)" ]
cmp "$tmpdir/libsepol.mk.orig" "$openwrt/package/libs/libsepol/Makefile"
grep -Fq "option geoip_type 'geoip'" "$openwrt/feeds/sbwml/luci-app-mosdns/root/etc/config/mosdns"
grep -Fqx 'append_addnmount() {' \
  "$openwrt/package/network/services/dnsmasq/files/dnsmasq.init"
grep -Fqx $'\t[ -e "$1" ] || return 0' \
  "$openwrt/package/network/services/dnsmasq/files/dnsmasq.init"
grep -Fqx $'\tconfig_list_foreach "$cfg" "addnmount" append_addnmount' \
  "$openwrt/package/network/services/dnsmasq/files/dnsmasq.init"
grep -Eq '^applied_common=dnsmasq-addnmount-jail\.patch sha256:[0-9a-f]{64}$' \
  "$report"
# Exercise the package patch installed by the common layer. The kernel header
# must supply the missing libc symbol, never override one already provided.
f2fs_fixture="$tmpdir/f2fs-mman"
mkdir -p "$f2fs_fixture/tools/f2fs_io" "$f2fs_fixture/inc/sys" "$f2fs_fixture/inc/linux"
cat > "$f2fs_fixture/tools/f2fs_io/f2fs_io.c" <<'SRC'
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/sendfile.h>
#include <sys/stat.h>
#include <sys/types.h>
_Static_assert(MADV_POPULATE_READ == EXPECTED, "wrong advice provider");
SRC
for h in stdlib.h string.h sys/{mman,sendfile,stat,types}.h; do touch "$f2fs_fixture/inc/$h"; done
patch -s -d "$f2fs_fixture" --fuzz=0 -p1 < \
  "$openwrt/package/utils/f2fs-tools/patches/102-f2fs_io-include-linux-mman.patch"
echo '#define MADV_POPULATE_READ 701' > "$f2fs_fixture/inc/linux/mman.h"
cc -nostdinc -I"$f2fs_fixture/inc" -DEXPECTED=701 -fsyntax-only "$f2fs_fixture/tools/f2fs_io/f2fs_io.c"
echo '#define MADV_POPULATE_READ 702' > "$f2fs_fixture/inc/sys/mman.h"
echo '#error kernel header not needed' > "$f2fs_fixture/inc/linux/mman.h"
cc -nostdinc -I"$f2fs_fixture/inc" -DEXPECTED=702 -fsyntax-only "$f2fs_fixture/tools/f2fs_io/f2fs_io.c"
# Exercise the generated launch arguments, including values that must remain a
# single argument after upstream's switch to positional-parameter construction.
PASSWALL_APP="$openwrt/feeds/passwall/luci-app-passwall/root/usr/share/passwall/app.sh" \
CAPTURE="$tmpdir/ipt2socks-args" bash <<'SH'
set -e
source "$PASSWALL_APP"
first_type() { printf '%s\n' "$1"; }
get_host_ip() { printf '%s\n' "$2"; }
ln_run() { printf '%s\0' "$@" > "$CAPTURE"; }
run_ipt2socks flag=test tcp_tproxy=1 local_port=1234 \
  socks_address=127.0.0.1 socks_port=1080 \
  'socks_username=user name' 'socks_password=pass word' 'log_file=/tmp/test log'
SH
python3 - "$tmpdir/ipt2socks-args" <<'PY'
from pathlib import Path
import sys

args = Path(sys.argv[1]).read_bytes().decode().rstrip('\0').split('\0')
assert args[:3] == ['ipt2socks', 'ipt2socks_test_TCP_UDP', '/tmp/test log'], args
assert '-j' not in args, args  # No repository worker override.
for option, expected in { '-l': '1234', '-b': '0.0.0.0', '-B': '::',
                         '-s': '127.0.0.1', '-p': '1080', '-a': 'user name',
                         '-k': 'pass word', '-o': '60', '-n': '65535'}.items():
    assert args.count(option) == 1 and args[args.index(option) + 1] == expected, args
assert '-v' in args and '-R' not in args, args
PY
grep -Fqx $'\t\tuci -q del_list dhcp.@dnsmasq[0].addnmount="${GLOBAL_DNSMASQ_CONF_PATH}"' \
  "$openwrt/feeds/passwall/luci-app-passwall/root/usr/share/passwall/app.sh"
grep -Fqx $'\t\t[ ! -e "${GLOBAL_DNSMASQ_CONF_PATH}" ] || \\' \
  "$openwrt/feeds/passwall/luci-app-passwall/root/usr/share/passwall/app.sh"
[ "$(grep -Fc 'del_list dhcp.@dnsmasq[0].addnmount=' \
  "$openwrt/feeds/passwall/luci-app-passwall/root/usr/share/passwall/app.sh")" -eq 2 ]
grep -Eq '^applied_feed_passwall=dnsmasq-addnmount-lifecycle\.patch sha256:[0-9a-f]{64}$' \
  "$report"
grep -Fqx $'\ttcp_server=1' \
  "$openwrt/feeds/kenzo/luci-app-adguardhome/root/etc/init.d/AdGuardHome"
adguard_init="$openwrt/feeds/kenzo/luci-app-adguardhome/root/etc/init.d/AdGuardHome"
[ "$(grep -Fc 'local LAN_DEVICE="$(uci -q get network.lan.device)"' "$adguard_init")" -eq 2 ]
[ "$(grep -Fc -- '-i "$LAN_DEVICE"' "$adguard_init")" -eq 16 ]
grep -Fqx $'\tiptables -t mangle -I PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j RETURN >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tiptables -t mangle -I PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j RETURN >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tip6tables -t mangle -I PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j RETURN >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tip6tables -t mangle -I PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j RETURN >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tiptables -t nat -I PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\t[ "$tcp_server" = "1" ] && iptables -t nat -I PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tip6tables -t nat -I PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\t[ "$tcp_server" = "1" ] && ip6tables -t nat -I PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tiptables -t nat -I OUTPUT -d 127.0.0.1/32 -p udp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\t[ "$tcp_server" = "1" ] && iptables -t nat -I OUTPUT -d 127.0.0.1/32 -p tcp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\tip6tables -t nat -I OUTPUT -d ::1/128 -p udp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\t[ "$tcp_server" = "1" ] && ip6tables -t nat -I OUTPUT -d ::1/128 -p tcp --dport 53 -j REDIRECT --to-ports "$AdGuardHome_PORT" >/dev/null 2>&1' "$adguard_init"
grep -Fqx $'\twhile iptables -t nat -D PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile iptables -t nat -D PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile ip6tables -t nat -D PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile ip6tables -t nat -D PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile iptables -t nat -D OUTPUT -d 127.0.0.1/32 -p udp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile iptables -t nat -D OUTPUT -d 127.0.0.1/32 -p tcp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile ip6tables -t nat -D OUTPUT -d ::1/128 -p udp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile ip6tables -t nat -D OUTPUT -d ::1/128 -p tcp --dport 53 -j REDIRECT --to-ports "$OLD_PORT" >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile iptables -t mangle -D PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j RETURN >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile iptables -t mangle -D PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j RETURN >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile ip6tables -t mangle -D PREROUTING -i "$LAN_DEVICE" -p udp --dport 53 -j RETURN >/dev/null 2>&1; do :; done' "$adguard_init"
grep -Fqx $'\twhile ip6tables -t mangle -D PREROUTING -i "$LAN_DEVICE" -p tcp --dport 53 -j RETURN >/dev/null 2>&1; do :; done' "$adguard_init"
[ "$(grep -Fc 'lock /var/lock/AdGuardHome.redirect' "$adguard_init")" -eq 1 ]
[ "$(grep -Fc 'lock -u /var/lock/AdGuardHome.redirect' "$adguard_init")" -eq 1 ]
grep -Fqx $'\t_do_redirect_locked "$@"' "$adguard_init"
grep -Fqx '_do_redirect_locked()' "$adguard_init"
if grep -Fq -- '-d "$IP" --dport 53' "$adguard_init"; then
  echo "AdGuardHome redirect still depends on local destination addresses" >&2
  exit 1
fi
if grep -Fq 'redirect_local' "$adguard_init"; then
  echo "AdGuardHome redirect unexpectedly retains a second local toggle" >&2
  exit 1
fi
grep -Eq '^applied_feed_kenzo=adguardhome-dns-redirect-dualstack\.patch sha256:[0-9a-f]{64}$' \
  "$report"
smartdns_bind_patch="$openwrt/feeds/packages/net/smartdns/patches/100-deduplicate-loopback-bind.patch"
[ -f "$smartdns_bind_patch" ]
grep -Fqx $'+\tif [ -n "$devices" ]; then' "$smartdns_bind_patch"
grep -Fqx $'+\t\tcase " $devices " in' "$smartdns_bind_patch"
grep -Fqx $'+\t\t\t*" lo "*) ;;' "$smartdns_bind_patch"
grep -Fqx $'+\t\t\t*) devices="$devices lo" ;;' "$smartdns_bind_patch"
smartdns_source="$tmpdir/smartdns-source"
mkdir -p "$smartdns_source/package/openwrt/files/etc/init.d"
cat > "$smartdns_source/package/openwrt/files/etc/init.d/smartdns" <<'EOF'
conf_append_bind() {
	devices=$(echo "$devices" | sed 's/,/ /g')
	[ ! -z "$devices" ] && devices="$devices lo"
	[ -z "$devices" ] && devices="-"
}
EOF
patch -d "$smartdns_source" -p1 --batch --forward < "$smartdns_bind_patch"
smartdns_init="$smartdns_source/package/openwrt/files/etc/init.d/smartdns"
grep -Fqx $'\tif [ -n "$devices" ]; then' "$smartdns_init"
grep -Fqx $'\t\t\t*" lo "*) ;;' "$smartdns_init"
if grep -Fq '[ ! -z "$devices" ] && devices="$devices lo"' "$smartdns_init"; then
  echo "SmartDNS package patch retained the duplicate loopback append" >&2
  exit 1
fi
grep -Eq '^applied_feed_packages=smartdns-loopback-bind-deduplicate\.patch sha256:[0-9a-f]{64}$' \
  "$report"
grep -Fxq $'\t$(MAKE) -C $(PKG_BUILD_DIR) $(TARGET_CONFIGURE_OPTS) CC="$(TARGET_CC)" CFLAGS="$(TARGET_CFLAGS) -Wall" LDFLAGS="$(TARGET_LDFLAGS)"' \
  "$openwrt/feeds/small/tcping/Makefile"
if grep -Eq '^PKG_(VERSION|HASH):=' "$openwrt/feeds/small/tcping/Makefile"; then
  echo "tcping compatibility fixture unexpectedly depends on version/hash fields" >&2
  exit 1
fi
grep -qx 'source_compatibility_mosdns_full_geoip_default_status=inserted' "$report"
grep -qx 'source_compatibility_tcping_target_make_environment_status=inserted' "$report"
grep -qx 'source_compatibility_tcping_target_make_environment_detail=$(TARGET_CONFIGURE_OPTS)' "$report"
grep -qx 'source_compatibility_zram_selected_kernel_backend_status=upstream' "$report"
grep -qx 'source_compatibility_zram_selected_kernel_backend_detail=KERNEL_ZRAM_BACKEND_LZ4@LINUX_6_12' "$report"
grep -qx 'source_compatibility_image_cyclonedx_sbom_status=inserted' "$report"
grep -qx 'source_compatibility_image_cyclonedx_sbom_detail=Image/Manifest' "$report"
python3 - "$repo_root/profiles/common/source-compatibility.json" \
  "$openwrt/include/image.mk" <<'PY'
import json
import pathlib
import sys

policy = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
rule = next(item for item in policy["rules"] if item["id"] == "image-cyclonedx-sbom")
text = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
assert text.count("\n".join(rule["block"])) == 1
assert all(marker in text for marker in rule["accepted_semantics"][0])
PY
grep -qx 'bbr_provider=fixture-single' "$report"
grep -qx 'bbrv3_patch_count=1' "$report"
grep -qx 'patch-report-v3' "$report"
grep -qx 'bbrv3_module_version_status=compatibility-installed' "$report"
grep -qx 'bbrv3_module_version_destination=target/linux/generic/hack-6.12/996-bbrv3-module-version.patch' "$report"
grep -qx 'assertion_BBR_VERSION=3' "$report"
grep -qx 'assertion_module_version_metadata=retained' "$report"

# The x86 nested kernel patch is applicable only when BOTH the kernel series
# and the explicitly selected offload package match. Use the real layer parser.
xdir="$tmpdir/x86-input"
mkdir -p "$xdir" "$openwrt/target/linux/x86" "$openwrt/target/linux/generic/hack-7.3"
python3 - "$repo_root/patchsets/x86-n5105-pve/linux-7.3-xt-flowoffload.patch" \
  "$openwrt/target/linux/generic/hack-7.3/650-netfilter-add-xt_FLOWOFFLOAD-target.patch" <<'PYFLOW'
import pathlib, re, sys
outer, fixture = map(pathlib.Path, sys.argv[1:])
inner = [line[1:] for line in outer.read_text().splitlines()
         if line.startswith("+") and not line.startswith("+++ ")]
old = []
for line in inner:
    match = re.match(r"@@ -(\d+),\d+ \+\d+,\d+ @@", line)
    if match:
        old.extend(["/* fixture gap */"] * (int(match[1]) - 1 - len(old)))
    elif line.startswith((" ", "-")) and not line.startswith("--- "):
        old.append(line[1:])
target = "net/netfilter/xt_FLOWOFFLOAD.c"
fixture.write_text("--- /dev/null\n+++ b/" + target + "\n@@ -0,0 +1," + str(len(old)) + " @@\n" +
                   "".join("+" + line + "\n" for line in old))
PYFLOW
cp -r "$lock_dir/bbr3" "$xdir/"
cp -r "$xdir/bbr3/6.12" "$xdir/bbr3/7.3"
for series in 6.12 7.3; do
  python3 - "$lock_dir/source-lock.json" "$series" "$xdir/source-lock.json" <<'PYX'
import json,sys
doc=json.loads(open(sys.argv[1]).read().replace("6.12",sys.argv[2]).replace('"r4s"', '"x86-n5105-pve"').replace("rockchip", "x86"))
with open(sys.argv[3], "w") as out:
    json.dump(doc,out)
PYX
  printf 'KERNEL_PATCHVER:=%s\n' "$series" > "$openwrt/target/linux/x86/Makefile"
  if [ "$series" = 7.3 ]; then
    sed 's/^CONFIG_PACKAGE_kmod-ipt-offload=y$/# CONFIG_PACKAGE_kmod-ipt-offload is not set/' "$x86_seed" > "$xdir/off.seed"
    bash "$repo_root/scripts/apply-profile-patches.sh" x86-n5105-pve "$openwrt" "$xdir/source-lock.json" "$xdir/off.report" "$xdir/off.seed"
    grep -q '^skipped_device=linux-7.3-xt-flowoffload.patch' "$xdir/off.report"
  fi
  bash "$repo_root/scripts/apply-profile-patches.sh" x86-n5105-pve "$openwrt" "$xdir/source-lock.json" "$xdir/$series.report" "$x86_seed"
done
grep -q '^skipped_device=linux-7.3-xt-flowoffload.patch' "$xdir/6.12.report"
grep -q '^applied_device=linux-7.3-xt-flowoffload.patch' "$xdir/7.3.report"
# Simulate upstream adopting the fix; use the already materialized inner
# patch as a distinct native stack entry and ensure the local copy is removed.
hack="$openwrt/target/linux/generic/hack-7.3"
cp "$hack/650-zz-xt-flowoffload-path-context.patch" "$hack/650-zy-native-api.patch"
bash "$repo_root/scripts/apply-profile-patches.sh" x86-n5105-pve "$openwrt" "$xdir/source-lock.json" "$xdir/native.report" "$x86_seed"
grep -qx 'skipped_device=linux-7.3-xt-flowoffload.patch upstream-equivalent' "$xdir/native.report"
[ ! -e "$hack/650-zz-xt-flowoffload-path-context.patch" ]
# Unknown source layout must fail, not silently skip.
sed -i 's/dev_fill_forward_path(dev, ha, stack)/unknown_forward_path(dev, ha, stack)/' "$hack/650-netfilter-add-xt_FLOWOFFLOAD-target.patch"
rm "$hack/650-zy-native-api.patch"
if bash "$repo_root/scripts/apply-profile-patches.sh" x86-n5105-pve "$openwrt" "$xdir/source-lock.json" "$xdir/drift.report" "$x86_seed" >"$xdir/drift.log" 2>&1; then
  echo "unknown upstream FLOWOFFLOAD API accepted" >&2; exit 1
fi
grep -q 'neither compatible nor already fixed' "$xdir/drift.log"

# The same semantic rule extends whatever selected kernel series the lock
# provides; neither the policy nor the implementation enumerates 6.18.
# An unselected feature must not read or mutate its source.
zram_mk="$openwrt/package/kernel/linux/modules/other.mk"
mv "$zram_mk" "$zram_mk.held"
python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$tmpdir/x86-compat-report" 6.18 "$x86_seed"
grep -qx 'source_compatibility_zram_selected_kernel_backend_status=not-selected' "$tmpdir/x86-compat-report"
mv "$zram_mk.held" "$zram_mk"
zram_618_report="$tmpdir/source-compatibility-zram-618.txt"
python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$zram_618_report" 6.18 "$seed"
grep -Fqx '    if LINUX_6_12 || LINUX_6_18' \
  "$openwrt/package/kernel/linux/modules/other.mk"
grep -qx 'source_compatibility_zram_selected_kernel_backend_status=inserted' \
  "$zram_618_report"
grep -qx 'source_compatibility_zram_selected_kernel_backend_detail=KERNEL_ZRAM_BACKEND_LZ4@LINUX_6_18' \
  "$zram_618_report"

zram_618_second_report="$tmpdir/source-compatibility-zram-618-second.txt"
python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$zram_618_second_report" 6.18 "$seed"
grep -qx 'source_compatibility_zram_selected_kernel_backend_status=upstream' \
  "$zram_618_second_report"

# A changed conditional must not be mistaken for an unconditional upstream
# implementation; ambiguous semantics remain a hard failure.
cp "$openwrt/package/kernel/linux/modules/other.mk" "$tmpdir/other.mk.valid"
sed -i 's/if LINUX_6_12 || LINUX_6_18/if LINUX_6_12 \&\& EXPERIMENTAL_ZRAM/' \
  "$openwrt/package/kernel/linux/modules/other.mk"
if python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$tmpdir/source-compatibility-zram-drift.txt" 6.18 "$seed" \
  >"$tmpdir/source-compatibility-zram-drift.out" 2>&1; then
  echo "zram compatibility accepted a non-canonical kernel guard" >&2
  exit 1
fi
grep -Fq 'non-canonical kernel-series guard' \
  "$tmpdir/source-compatibility-zram-drift.out"
cp "$tmpdir/other.mk.valid" "$openwrt/package/kernel/linux/modules/other.mk"

second_report="$tmpdir/patch-report-second.txt"
bash "$repo_root/scripts/apply-profile-patches.sh" \
  r4s "$openwrt" "$lock_dir/source-lock.json" "$second_report" "$seed"
cmp "$tmpdir/libsepol.mk.orig" "$openwrt/package/libs/libsepol/Makefile"
[ "$(grep -Fo '$(TARGET_CONFIGURE_OPTS)' "$openwrt/feeds/small/tcping/Makefile" | wc -l)" -eq 1 ]
grep -qx 'source_compatibility_mosdns_full_geoip_default_status=upstream' "$second_report"
grep -qx 'source_compatibility_tcping_target_make_environment_status=upstream' "$second_report"
grep -qx 'source_compatibility_zram_selected_kernel_backend_status=upstream' "$second_report"
grep -qx 'source_compatibility_image_cyclonedx_sbom_status=upstream' "$second_report"
grep -Eq '^present_common=dnsmasq-addnmount-jail\.patch sha256:[0-9a-f]{64}$' \
  "$second_report"
grep -Eq '^present_feed_passwall=dnsmasq-addnmount-lifecycle\.patch sha256:[0-9a-f]{64}$' \
  "$second_report"
grep -Eq '^present_feed_kenzo=adguardhome-dns-redirect-dualstack\.patch sha256:[0-9a-f]{64}$' \
  "$second_report"
grep -Eq '^present_feed_packages=smartdns-loopback-bind-deduplicate\.patch sha256:[0-9a-f]{64}$' \
  "$second_report"
grep -qx 'bbrv3_module_version_status=compatibility-present' "$second_report"

# Prove that a future provider retaining the field itself does not require a
# second profile-specific rule or leave the repository companion installed.
rm "$openwrt/target/linux/generic/hack-6.12/995-bbrv3.patch" \
  "$openwrt/target/linux/generic/hack-6.12/996-bbrv3-module-version.patch"
sed -i \
  's/MODULE_VERSION(__stringify(BBR_VERSION));/MODULE_INFO(version, __stringify(BBR_VERSION));/' \
  "$lock_dir/bbr3/6.12/0001-bbrv3.patch"
python3 - "$lock_dir/source-lock.json" \
  "$lock_dir/bbr3/6.12/0001-bbrv3.patch" <<'PY'
import hashlib
import json
import sys

lock_path, patch_path = sys.argv[1:]
with open(lock_path, encoding="utf-8") as handle:
    lock = json.load(handle)
with open(patch_path, "rb") as handle:
    digest = hashlib.sha256(handle.read()).hexdigest()
lock["kernel_features"]["bbr3"]["ports"]["6.12"]["patches"][0]["sha256"] = digest
with open(lock_path, "w", encoding="utf-8") as handle:
    json.dump(lock, handle, indent=2, sort_keys=True)
    handle.write("\n")
PY
upstream_module_report="$tmpdir/patch-report-upstream-module.txt"
bash "$repo_root/scripts/apply-profile-patches.sh" \
  r4s "$openwrt" "$lock_dir/source-lock.json" "$upstream_module_report" "$seed"
[ ! -e "$openwrt/target/linux/generic/hack-6.12/996-bbrv3-module-version.patch" ]
grep -qx 'bbrv3_module_version_status=upstream' "$upstream_module_report"

cat > "$openwrt/feeds/small/tcping/Makefile" <<'EOF'
include $(TOPDIR)/rules.mk
PKG_NAME:=tcping
include $(INCLUDE_DIR)/package.mk

define Build/Compile
	$(MAKE) -C $(PKG_BUILD_DIR) $(MAKE_FLAGS)
endef
EOF
third_report="$tmpdir/source-compatibility-upstream.txt"
python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" "$third_report" 6.12 "$seed"
grep -qx 'source_compatibility_tcping_target_make_environment_status=upstream' "$third_report"
grep -qx 'source_compatibility_tcping_target_make_environment_detail=$(MAKE_FLAGS)' "$third_report"

# A future Lean-native generator is an equivalent complete semantic set and
# does not depend on the isolated overlay files.
python3 - "$repo_root/profiles/common/source-compatibility.json" \
  "$openwrt/include/image.mk" <<'PY'
import json
import pathlib
import sys

policy = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
rule = next(item for item in policy["rules"] if item["id"] == "image-cyclonedx-sbom")
block = "\n".join(rule["block"])
isolated_generator = "$(TOPDIR)/" + rule["accepted_semantics"][0][1]
native_generator = rule["accepted_semantics"][1][1]
native_block = block.replace(isolated_generator, native_generator)
assert native_block != block
pathlib.Path(sys.argv[2]).write_text(
    "define Image/Manifest\n\t@echo fixture-manifest\n\n"
    + native_block
    + "\nendef\n",
    encoding="utf-8",
)
PY
rm "$openwrt/scripts/openwrt-sbom/package-metadata.pl" \
  "$openwrt/scripts/openwrt-sbom/metadata.pm"
native_report="$tmpdir/source-compatibility-native.txt"
python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" "$native_report" 6.12 "$seed"
grep -qx 'source_compatibility_image_cyclonedx_sbom_status=upstream' "$native_report"

cat > "$openwrt/feeds/small/tcping/Makefile" <<'EOF'
include $(TOPDIR)/rules.mk
PKG_NAME:=tcping
include $(INCLUDE_DIR)/package.mk

define Build/Compile
	$(MAKE) -C $(PKG_BUILD_DIR) CC="$(TARGET_CC)"
endef
EOF
if python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$tmpdir/source-compatibility-drift.txt" 6.12 "$seed" \
  >"$tmpdir/source-compatibility-drift.out" 2>&1; then
  echo "tcping compatibility unexpectedly accepted a changed custom recipe" >&2
  exit 1
fi
grep -Fq 'recipe no longer contains required fragments' "$tmpdir/source-compatibility-drift.out"

# A partially copied upstream SBOM block is ambiguous and must fail instead of
# being duplicated or accepted. The fixture derives its marker from the policy.
cat > "$openwrt/feeds/small/tcping/Makefile" <<'EOF'
include $(TOPDIR)/rules.mk
PKG_NAME:=tcping
include $(INCLUDE_DIR)/package.mk
EOF
python3 - "$repo_root/profiles/common/source-compatibility.json" \
  "$openwrt/include/image.mk" <<'PY'
import json
import pathlib
import sys

policy = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
rule = next(item for item in policy["rules"] if item["id"] == "image-cyclonedx-sbom")
path = pathlib.Path(sys.argv[2])
path.write_text(
    "define Image/Manifest\n\t@echo fixture-manifest\n\n"
    + rule["block"][0]
    + "\n"
    + rule["block"][-1]
    + "\nendef\n",
    encoding="utf-8",
)
PY
if python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$tmpdir/source-compatibility-partial.txt" 6.12 "$seed" \
  >"$tmpdir/source-compatibility-partial.out" 2>&1; then
  echo "image SBOM compatibility unexpectedly accepted a partial semantic block" >&2
  exit 1
fi
grep -Fq 'has a partial semantic block' "$tmpdir/source-compatibility-partial.out"

# With no native block, insertion must prove that both isolated generator
# files exist; it may not leave a Make rule pointing at a missing tool.
cat > "$openwrt/include/image.mk" <<'EOF'
define Image/Manifest
	@echo fixture-manifest
endef
EOF
if python3 "$repo_root/scripts/apply-source-compatibility.py" \
  "$repo_root/profiles/common/source-compatibility.json" "$openwrt" \
  "$tmpdir/source-compatibility-missing-generator.txt" 6.12 "$seed" \
  >"$tmpdir/source-compatibility-missing-generator.out" 2>&1; then
  echo "image SBOM compatibility accepted a missing generator" >&2
  exit 1
fi
grep -Fq 'required file is missing' \
  "$tmpdir/source-compatibility-missing-generator.out"

echo "Dynamic BBRv3 patch applicator tests passed."
