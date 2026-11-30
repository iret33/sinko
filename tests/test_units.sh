#!/usr/bin/env bash
# The systemd units: they parse (systemd-analyze, when it is installed), and the scheduler's unit keeps the
# hardening it can have without stopping what the scheduler does (see the comments in systemd/sinko.service).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"
fail() { echo "FAIL: $*" >&2; exit 1; }
UNITS="$REPO/systemd"

echo "--- every unit parses"
if command -v systemd-analyze >/dev/null; then
  WORK="$(mktemp -d -t sinko-test.XXXXXX)"
  trap 'rm -rf "$WORK"' EXIT
  for f in "$UNITS"/*.service "$UNITS"/*.timer; do
    # The programs live on the box, not here: point ExecStart at one that exists.
    sed -E 's|^(ExecStart=).*|\1/bin/true|; s|@PIHOLE@|/bin/true|' "$f" >"$WORK/$(basename "$f")"
  done
  ( cd "$WORK" && systemd-analyze verify ./*.service ./*.timer ) >"$WORK/verify.out" 2>&1 || { cat "$WORK/verify.out"; fail "systemd-analyze verify found a problem"; }
  grep -iE "unknown (key|lvalue|section)|invalid|failed" "$WORK/verify.out" && fail "systemd-analyze complained about a unit"
else
  echo "    (systemd-analyze is not installed: syntax not verified)"
fi

svc="$UNITS/sinko.service"
active() { grep -E "^$1=" "$svc" || true; }   # directives only: comment lines start with #
echo "--- sinko.service: state directory, restart policy, the hardening it already had"
[[ "$(active StateDirectory)" == "StateDirectory=sinko" ]] || fail "StateDirectory=sinko missing"
[[ "$(active StateDirectoryMode)" == "StateDirectoryMode=0700" ]] || fail "the state directory is not 0700"
[[ "$(active RuntimeDirectory)" == "RuntimeDirectory=sinko" ]] || fail "RuntimeDirectory=sinko missing (the scheduler's pulse lives in /run/sinko)"
[[ "$(active RuntimeDirectoryMode)" == "RuntimeDirectoryMode=0700" ]] || fail "the runtime directory is not 0700 (the program refuses a looser one, or changes it)"
[[ "$(active RuntimeDirectoryPreserve)" == "RuntimeDirectoryPreserve=restart" ]] || fail "the runtime directory would be deleted at every restart (the installer restarts the scheduler in an update)"
[[ "$(active Restart)" == "Restart=always" ]] || fail "the scheduler is not always restarted"
[[ "$(active RestartSec)" =~ ^RestartSec=([0-9]|[12][0-9]|30)$ ]] || fail "RestartSec is missing or longer than 30 seconds"
grep -q '^StartLimitIntervalSec=0$' "$svc" || fail "the unit can give up restarting (StartLimitIntervalSec=0 missing)"
grep -q '^ExecStart=/usr/bin/python3 /opt/sinko/bin/sinko run$' "$svc" || fail "ExecStart is not 'sinko run'"
for kept in NoNewPrivileges=yes ProtectHome=yes PrivateTmp=yes ProtectKernelTunables=yes ProtectControlGroups=yes; do
  grep -q "^$kept\$" "$svc" || fail "the existing hardening $kept was dropped"
done
echo "--- sinko.service: what the scheduler needs is not blocked"
[[ "$(active KillMode)" == "KillMode=process" ]] || fail "a restart of the scheduler would kill an update that runs as its child (KillMode=process)"
families="$(active RestrictAddressFamilies)"
for need in AF_UNIX AF_INET AF_INET6; do   # D-Bus (systemd-run, reboot), Pi-hole's API, GitHub
  [[ "$families" == *"$need"* ]] || fail "RestrictAddressFamilies lacks $need"
done
for blocking in ProtectSystem ReadWritePaths ReadOnlyPaths InaccessiblePaths PrivateDevices RestrictSUIDSGID RestrictNamespaces \
                CapabilityBoundingSet AmbientCapabilities User DynamicUser PrivateUsers SystemCallFilter MemoryDenyWriteExecute \
                ProtectProc ProcSubset PrivateNetwork IPAddressDeny UMask ProtectClock DevicePolicy DeviceAllow; do
  [[ -z "$(active "$blocking")" ]] || fail "$blocking is set: it can stop systemd-run, pihole-FTL, the installer fallback or the writes to /etc/sinko and /var/lib/sinko"
  grep -q "^#.*$blocking" "$svc" || fail "$blocking is not set, and the unit does not say why"
done
echo "--- sinko-lists.service: gravity runs behind the lock every Sinko-started gravity run takes (Pi-hole's gravity.sh has none)"
ls="$UNITS/sinko-lists.service"
[[ "$(grep -E '^ExecStart=' "$ls")" == "ExecStart=/usr/bin/flock -w 1800 /var/lib/sinko/gravity.lock @PIHOLE@ -g" ]] || fail "sinko-lists.service does not run 'pihole -g' under flock -w 1800 on /var/lib/sinko/gravity.lock"
grep -q '^Type=oneshot$' "$ls" || fail "the list refresh is not a oneshot (a waiting lock must not time out the start)"
grep -q '^TimeoutStartSec=' "$ls" && fail "a start timeout would end a run that waits for the lock"
grep -q '^StateDirectory=sinko$' "$ls" || fail "the folder of the lock file is not made by the unit (flock cannot open a lock file in a folder that is not there)"
grep -q '^StateDirectoryMode=0700$' "$ls" || fail "the state folder would not be root only"
echo "--- bin/sinko takes the same lock (the box program's gravity runs and the unit's must be serialised by one file)"
if grep -q 'gravity.lock' "$REPO/bin/sinko"; then
  grep -q 'flock' "$REPO/bin/sinko" || fail "bin/sinko names the gravity lock but does not use flock"
else
  echo "    NOTE: bin/sinko does not mention gravity.lock in this tree (the box engineer's change is not merged here)"
fi
echo "--- sinko-remote.service: the agent for reaching the box from away, restarted always, in a tight sandbox (the internet reaches it)"
rs="$UNITS/sinko-remote.service"
ractive() { grep -E "^$1=" "$rs" || true; }
[[ "$(ractive ExecStart)" == "ExecStart=/usr/bin/python3 /opt/sinko/bin/sinko remote" ]] || fail "ExecStart is not 'sinko remote'"
[[ "$(ractive Restart)" == "Restart=always" ]] || fail "the agent is not always restarted"
grep -q '^StartLimitIntervalSec=0$' "$rs" || fail "the agent can give up restarting"
[[ "$(ractive ConfigurationDirectory)" == "ConfigurationDirectory=sinko/remote" ]] || fail "the agent's folder (/etc/sinko/remote) is not its configuration directory"
[[ "$(ractive ConfigurationDirectoryMode)" == "ConfigurationDirectoryMode=0700" ]] || fail "the agent's folder is not root only"
for need in NoNewPrivileges=yes ProtectSystem=strict ProtectHome=yes PrivateTmp=yes PrivateDevices=yes ProtectKernelTunables=yes \
            ProtectKernelModules=yes ProtectControlGroups=yes RestrictNamespaces=yes RestrictSUIDSGID=yes LockPersonality=yes \
            SystemCallFilter=@system-service UMask=0077; do
  grep -q "^$need\$" "$rs" || fail "sinko-remote.service lacks $need"
done
[[ "$(ractive CapabilityBoundingSet)" == "CapabilityBoundingSet=CAP_DAC_READ_SEARCH" ]] || fail "the agent keeps more capabilities than reading Pi-hole's settings needs (it binds to no interface since 3.4.1: no CAP_NET_RAW)"
[[ "$(ractive RestrictAddressFamilies)" == "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" ]] || fail "the agent's address families changed"
grep -q '^ReadWritePaths=' "$rs" && fail "the agent writes nothing but its own folder"
grep -q '^WantedBy=multi-user.target$' "$rs" || fail "the agent cannot be enabled"
echo "--- sinko-remote.service starts only a program that has the agent (a release from before 3.4.0, put back by the curl installer or by 3.3.x's engine, leaves the unit behind)"
# The installer of such a release has never heard of this unit, so it stays enabled. Started on a program without the agent it
# would fail every 10 s for ever (Restart=always, StartLimitIntervalSec=0). An ExecCondition= that exits 1 to 254 skips the start
# instead, and from systemd 251 on a skipped start is not restarted: service_shall_restart() returns false for Restart=always when
# the result is SERVICE_SKIP_CONDITION (seen on 252 and 257, Debian 12 and 13: NRestarts stays 0, the unit stays inactive). On 247
# to 250 (Debian 11, Ubuntu 22.04; systemd's NEWS for 251) it is restarted every 10 s until the unit is removed or disabled.
cond="$(ractive ExecCondition)"
# "+": grep runs without the sandbox's restrictions. With them, one that cannot be set up (226/NAMESPACE, 228/SECCOMP) exits 1 to
# 254 too, and would stop the agent quietly as "no agent here" instead of failing visibly (seen on systemd 252 and 257).
grep -qE '^(BindPaths|BindReadOnlyPaths)=' "$rs" && fail "systemd sets up BindPaths= and BindReadOnlyPaths= for a \"+\" command too: a missing path would skip the agent quietly"
[[ "$cond" =~ ^ExecCondition=\+/bin/grep\ -qsF\ \"([^\"]+)\"\ /opt/sinko/bin/sinko$ ]] \
  || fail "ExecCondition is not a grep of the installed program for the agent's mark, run outside the sandbox (+): $cond"
mark="${BASH_REMATCH[1]}"
[[ "$(grep -cF "$mark" "$REPO/bin/sinko")" == 1 ]] || fail "bin/sinko must hold the mark the unit looks for exactly once (without it the agent never starts): $mark"
grep -qE '^RestartPreventExitStatus=' "$rs" && fail "the agent's own errors exit with 2 too: RestartPreventExitStatus=2 would stop a real crash from being restarted"
condition() {  # the unit's own command line (without systemd's "+"), on another file than /opt/sinko/bin/sinko
  local cmd="${cond#ExecCondition=+}"
  cmd="${cmd// \/opt\/sinko\/bin\/sinko/ $(printf %q "$1")}"
  [[ -x /bin/grep ]] || cmd="grep${cmd#/bin/grep}"      # a Mac keeps grep in /usr/bin; Debian has /bin/grep (merged /usr or not)
  eval "$cmd"
}
skipped() {  # systemd skips the start (it does not fail it) for 1 to 254; grep says 1 for "not there" and 2 for no file
  local rc=0
  condition "$1" || rc=$?
  [[ "$rc" == "$3" ]] || fail "the condition on $2 exited with $rc, not grep's $3 (127 would be a command line that did not run)"
}
COND="$(mktemp -d -t sinko-test.XXXXXX)"
trap 'rm -rf "$COND" "${WORK:-}"' EXIT
condition "$REPO/bin/sinko" || fail "the condition refuses this release's own program"
grep -vF "$mark" "$REPO/bin/sinko" >"$COND/older"
skipped "$COND/older" "a program without the agent" 1
skipped "$COND/missing" "no program at all (uninstalled)" 2
if git -C "$REPO" cat-file -e v3.3.3:bin/sinko 2>/dev/null; then
  git -C "$REPO" show v3.3.3:bin/sinko >"$COND/sinko-3.3.3"
  skipped "$COND/sinko-3.3.3" "the program of 3.3.3" 1
else
  echo "    (no tag v3.3.3 in this checkout: 3.3.3's program not tried)"
fi
grep -qE "^# .*SERVICE_SKIP_CONDITION|^# .*not restarted" "$rs" || fail "the unit does not say why Restart=always cannot loop on a skipped start"
echo "--- sinko-firstboot.service: only while the flag exists, before SSH and the scheduler, after the network, a clean exit is a success"
fb="$UNITS/sinko-firstboot.service"
grep -q '^ConditionPathExists=/var/lib/sinko/firstboot$' "$fb" || fail "the first-start unit is not guarded by the flag file"
grep -q '^Type=oneshot$' "$fb" || fail "the first-start unit is not a oneshot"
grep -q '^ExecStart=/opt/sinko/tools/firstboot.sh$' "$fb" || fail "the first-start unit does not run tools/firstboot.sh"
grep -E '^Before=' "$fb" | grep -q 'ssh.service' || fail "SSH could start before its new host keys exist"
grep -E '^Before=' "$fb" | grep -q 'sinko.service' || fail "the scheduler could start (and make an install id) before firstboot"
grep -E '^Before=' "$fb" | grep -q 'ssh.socket' && fail "Before=ssh.socket makes an ordering loop with the default dependencies (basic.target waits for sockets.target); systemd then drops a job at random"
grep -E '^After=' "$fb" | grep -q 'network-online.target' || fail "the first-start unit does not wait for the network"
grep -q '^WantedBy=multi-user.target$' "$fb" || fail "the first-start unit cannot be enabled"
grep -q '^Restart=' "$fb" && fail "a restart policy would loop on a box that has no network yet"
echo "--- sinko-firstboot.service makes no ordering cycle where ssh is socket-activated (ssh.socket enabled)"
if command -v systemd-analyze >/dev/null; then
  CYC="$(mktemp -d -t sinko-test.XXXXXX)"
  trap 'rm -rf "$CYC" "${WORK:-}" "${COND:-}"' EXIT
  printf '[Unit]\nDescription=ssh socket\n[Socket]\nListenStream=22\n[Install]\nWantedBy=sockets.target\n' >"$CYC/ssh.socket"
  printf '[Unit]\nDescription=ssh\nAfter=network.target\n[Service]\nExecStart=/bin/true\n' >"$CYC/ssh.service"
  sed -E 's|^(ExecStart=).*|\1/bin/true|' "$fb" >"$CYC/real.service"
  sed -E 's|^(ExecStart=).*|\1/bin/true|; s|^(Before=.*)|\1 ssh.socket|' "$fb" >"$CYC/looping.service"
  # The units are verified together with the targets the default dependencies hang on (basic.target waits for sockets.target).
  has_cycle() {
    local out
    out="$( cd "$CYC" && systemd-analyze verify "./$1" ./ssh.socket ./ssh.service basic.target sockets.target multi-user.target 2>&1 || true )"
    grep -q "ordering cycle" <<<"$out"
  }
  if has_cycle looping.service; then
    has_cycle real.service && fail "sinko-firstboot.service makes an ordering cycle with ssh.socket"
  else
    echo "    (this systemd-analyze does not report cycles: not verified)"
  fi
else
  echo "    (systemd-analyze is not installed: ordering not verified)"
fi
echo "units tests passed"
