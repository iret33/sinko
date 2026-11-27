#!/usr/bin/env bash
# End-to-end test of install.sh / uninstall.sh without a real Pi-hole.
# System commands (ip, systemctl, pihole, pihole-FTL, …) are replaced by stubs,
# the Pi-hole API by tests/mock_pihole.py, and files go under a temp "root".
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=tests/lib_stubs.sh disable=SC1091
. "$HERE/lib_stubs.sh"
PORT="${PORT:-18080}"
fake_system_init
# The machine that runs this test is not Debian; the installer is told what it would see on the box.
cat >"$WORK/os-release" <<'EOF'
PRETTY_NAME="Armbian 25.8 trixie"
ID=debian
VERSION_CODENAME=trixie
EOF
export SINKO_OS_RELEASE="$WORK/os-release"
echo kidsbox >"$ROOT/etc/hostname"

# A copy of the working tree to install from (SINKO_SRC), for the tests that need a release that differs from it.
src_copy() {  # name: prints the folder
  local d="$WORK/src-$1"
  rm -rf "$d"; mkdir -p "$d"
  git -C "$REPO" ls-files -z --cached --others --exclude-standard | tar -C "$REPO" --null -T - -cf - | tar -x -C "$d"
  printf '%s' "$d"
}

# Pretend an old 1.x page is installed
mkdir -p "$ROOT/var/www/html/parental"
echo '<script src="/parental/app.js"></script>' >"$ROOT/var/www/html/index.html"

echo "--- install"
bash "$REPO/install.sh" >"$WORK/install.out" 2>&1 || { cat "$WORK/install.out"; fail "install.sh exited non-zero"; }
out="$(cat "$WORK/install.out")"
grep -q "Sinko is ready" <<<"$out" || { echo "$out"; fail "no summary"; }
grep -q "Pi-hole v6 is already installed" <<<"$out" || fail "existing Pi-hole v6 (serve_all off) not recognised"
grep -q "ok    webserver.serve_all is true" <<<"$out" || fail "doctor did not confirm serve_all"
[[ -f "$ROOT/var/www/html/index.html" ]] || fail "index.html missing"
grep -q 'content="sinko"' "$ROOT/var/www/html/index.html" || fail "wrong index.html"
[[ ! -e "$ROOT/var/www/html/parental" ]] || fail "legacy page not removed"
[[ ! -e "$ROOT/var/www/html/index.html.pb-backup" ]] || fail "legacy page should not be backed up"
[[ -f "$ROOT/var/www/html/pb/app.js" && -f "$ROOT/var/www/html/pb/services.json" ]] || fail "assets missing"
for f in pb-core.js pb-live.js pb-picture.js; do          # the live picture's scripts: installed, and loaded by the page
  [[ -f "$ROOT/var/www/html/pb/$f" ]] || fail "$f was not installed"
  grep -q "/pb/$f" "$ROOT/var/www/html/index.html" || fail "index.html does not load $f"
done
python3 - "$ROOT/var/www/html/pb/domains.json" <<'PYEOF' || fail "domains.json is missing or wrong"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["v"] == 1 and d["domains"]["youtube.com"] == "youtube" and d["domains"]["googlevideo.com"] == "youtube", d["domains"].get("youtube.com")
assert len(d["domains"]) > 200
PYEOF
[[ -f "$ROOT/var/www/html/pb/fonts/plex-arabic-arabic-400.woff2" ]] || fail "fonts missing"
[[ -L "$ROOT/usr/local/bin/sinko" ]] || fail "cli link missing"
grep -q '^SINKO_HOSTNAME=family.lan' "$ROOT/etc/sinko/config" || fail "config not written"
grep -q '"webserver.serve_all": "true"' "$WORK/ftl.json" || fail "serve_all not enabled"
grep -q '192.168.1.9 nas.lan, 192.168.1.50 family.lan' "$WORK/ftl.json" || { cat "$WORK/ftl.json"; fail "dns.hosts not merged"; }
grep -q '/usr/local/bin/pihole -g\|pihole -g' "$ROOT/etc/systemd/system/sinko-lists.service" || fail "unit not rendered"
grep -q 'systemctl restart sinko.service' "$WORK/calls.log" || fail "service not started"
cmp -s "$REPO/systemd/sinko.service" "$ROOT/etc/systemd/system/sinko.service" || fail "the installed scheduler unit is not the one in the release"
[[ "$(stat -c %a "$ROOT/var/lib/sinko")" == 700 ]] || fail "the state folder is not 0700"
grep -q 'pihole -g' "$WORK/calls.log" || fail "gravity not run"
grep -q 'Asia/Bahrain' "$WORK/tz" || fail "timezone not set"
grep -q 'Keeping the existing password' <<<"$out" || fail "password should be kept"
curl -s "http://127.0.0.1:$PORT/api/auth" -H "sid: x" >/dev/null
lists="$(python3 - "$PORT" <<'EOF'
import json, sys, urllib.request
port = sys.argv[1]
req = urllib.request.Request("http://127.0.0.1:%s/api/auth" % port, data=b'{"password":"test"}',
                             headers={"Content-Type": "application/json"}, method="POST")
sid = json.load(urllib.request.urlopen(req))["session"]["sid"]
req = urllib.request.Request("http://127.0.0.1:%s/api/lists" % port, headers={"sid": sid})
lists = json.load(urllib.request.urlopen(req))["lists"]
print(len(lists), lists[0]["address"])
EOF
)"
[[ "$lists" == "20 https://raw.githubusercontent.com/iret33/sinko/master/lists/"* ]] || fail "lists: $lists"

echo "--- the box announces itself to the Sinko app (Bonjour), and box.json says which box it is"
svc="$ROOT/etc/avahi/services/sinko.service"
check_announcement() {  # version: the file avahi reads is exactly what the app looks for
  python3 - "$svc" "$1" <<'PYEOF'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
name = root.find("name")
assert name.text == "%h" and name.get("replace-wildcards") == "yes", "the name must follow the host name"
services = root.findall("service")
assert len(services) == 1, "one service only, not _http._tcp as well"
s = services[0]
assert s.find("type").text == "_sinko._tcp" and s.find("port").text == "80", (s.find("type").text, s.find("port").text)
txt = [t.text for t in s.findall("txt-record")]
assert txt == ["v=1", "version=" + sys.argv[2], "path=/", "info=/pb/box.json"], txt
PYEOF
}
[[ -f "$svc" && "$(stat -c %a "$svc")" == 644 ]] || fail "no announcement for the app in avahi's services folder (or not readable by avahi)"
check_announcement "$(tr -d '[:space:]' <"$REPO/VERSION")" || fail "the announcement is not what the app looks for"
grep -q 'systemctl --no-block try-reload-or-restart avahi-daemon.service' "$WORK/calls.log" || fail "avahi was not asked to reload the new announcement"
[[ -z "$(find "$ROOT/etc/avahi/services" -name '*.sinko-new')" ]] || fail "a temporary file was left in avahi's folder"
grep -q "The Sinko app can find this box" "$WORK/install.out" || fail "the installer does not say that the box is announced"
BOX_ID="$(cat "$ROOT/var/lib/sinko/box-id")"
[[ "$BOX_ID" =~ ^[0-9a-f]{32}$ && "$(stat -c %a "$ROOT/var/lib/sinko/box-id")" == 600 ]] || fail "the installation made no box id, or one that is not root-only"
[[ "$BOX_ID" != "$(cat "$ROOT/var/lib/sinko/install-id" 2>/dev/null)" ]] || fail "the box id is the counter's id"
check_box_json() {  # box id
  python3 - "$ROOT/var/www/html/pb/box.json" "$1" <<'PYEOF'
import json, sys
d = json.load(open(sys.argv[1]))
assert d["v"] == 1 and d["api"] == 1 and d["boxId"] == sys.argv[2] and d["hostname"] == "kidsbox", d
PYEOF
}
check_box_json "$BOX_ID" || fail "box.json does not say which box it is"

echo "--- the start page is stamped with the release's version (a phone must never mix the new page with the old scripts it still holds)"
VER="$(tr -d '[:space:]' <"$REPO/VERSION")"
page="$ROOT/var/www/html/index.html"
grep -q '@VERSION@' "$page" && fail "the installed start page still has the @VERSION@ marker"
[[ "$(stat -c %a "$page")" == 644 && -z "$(find "$ROOT/var/www/html" -maxdepth 1 -name '*.sinko-new')" ]] || fail "the start page has the wrong mode, or a temporary file was left"
check_asset_urls() {  # page version: every script and the stylesheet of /pb/ names the version, style.css and pb-core.js among them
  python3 - "$1" "$2" <<'PYEOF'
import re, sys
html, ver = open(sys.argv[1], encoding="utf-8").read(), sys.argv[2]
urls = re.findall(r'<script[^>]*\ssrc="(/pb/[^"]+)"', html) + re.findall(r'<link[^>]*rel="stylesheet"[^>]*\shref="(/pb/[^"]+)"', html)
assert urls, "the page loads nothing from /pb/"
for must in ("/pb/style.css", "/pb/pb-core.js"):
    assert any(u.startswith(must) for u in urls), "%s is not loaded by the page: %s" % (must, urls)
bad = [u for u in urls if not u.endswith("?v=" + ver)]
assert not bad, "addresses without ?v=%s: %s" % (ver, bad)
PYEOF
}
if grep -q '@VERSION@' "$REPO/web/index.html"; then
  check_asset_urls "$page" "$VER" || fail "an asset address of the installed page does not carry the version"
  echo "    the real page: every script and the stylesheet carry ?v=$VER"
else
  # The page's own change (web/index.html says /pb/style.css?v=@VERSION@ and so on) is made by the page engineer: until it is
  # in this tree only the installer's side can be shown, on a page that has the markers (below).
  echo "    NOTE: web/index.html has no @VERSION@ marker in this tree, so the real page's addresses cannot be checked here; the installer's side is checked on a page that has them"
fi
STAMP="$(src_copy stamp)"
cat >"$STAMP/web/index.html" <<'EOF'
<!DOCTYPE html><html><head><meta name="generator" content="sinko"><meta name="sinko-version" content="@VERSION@">
<link rel="stylesheet" href="/pb/style.css?v=@VERSION@">
<script src="/pb/pb-core.js?v=@VERSION@" defer></script>
<script src="/pb/app.js?v=@VERSION@" defer></script></head><body>@VERSION@ and @VERSION@</body></html>
EOF
printf '7.8.9\n' >"$STAMP/VERSION"
sed -i 's/^VERSION = "[^"]*"/VERSION = "7.8.9"/' "$STAMP/bin/sinko"
SINKO_SRC="$STAMP" bash "$STAMP/install.sh" >"$WORK/stamp.out" 2>&1 || { cat "$WORK/stamp.out"; fail "installing a release whose page has the version markers failed"; }
grep -q '@VERSION@' "$page" && fail "the markers were not replaced"
check_asset_urls "$page" 7.8.9 || fail "the stamped page does not carry the version in its asset addresses"
grep -q '<meta name="sinko-version" content="7.8.9">' "$page" || fail "the version meta tag was not stamped"
grep -q '7.8.9 and 7.8.9</body>' "$page" || fail "every marker on the page must be replaced, not only the first"
[[ "$(cat "$ROOT/var/www/html/pb/version.txt")" == 7.8.9 && "$(stat -c %a "$page")" == 644 && -z "$(find "$ROOT/var/www/html" -maxdepth 1 -name '*.sinko-new')" ]] || fail "the stamped page is not installed cleanly"
echo "    the announcement for the app follows the update; the box keeps its id"
check_announcement 7.8.9 || fail "the announcement still says the old version after an update"
check_box_json "$BOX_ID" || fail "an update changed the box id (the app would take the box for another one)"
echo "    a VERSION that is not a version number (it goes into the page's addresses) stops the installer before anything is changed"
BADV="$(src_copy badversion)"
printf '3.0.0;touch /tmp/x\n' >"$BADV/VERSION"
program_before="$(sha256sum "$ROOT/opt/sinko/bin/sinko")"
if SINKO_SRC="$BADV" bash "$BADV/install.sh" >"$WORK/badver.out" 2>&1; then fail "a VERSION with a semicolon in it was accepted"; fi
grep -q "does not hold a version number" "$WORK/badver.out" || { cat "$WORK/badver.out"; fail "no message about the VERSION file"; }
[[ "$(sha256sum "$ROOT/opt/sinko/bin/sinko")" == "$program_before" ]] || fail "files were changed although the VERSION file is unusable"
bash "$REPO/install.sh" >"$WORK/stamp2.out" 2>&1 || { cat "$WORK/stamp2.out"; fail "putting the real release back failed"; }
[[ "$(cat "$ROOT/var/www/html/pb/version.txt")" == "$VER" ]] || fail "the real release was not put back"
check_announcement "$VER" || fail "the announcement did not follow the version back"

"$ROOT/usr/local/bin/sinko" status | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["version"] and d["devices"] == []' || fail "status output is not the expected JSON"
"$ROOT/usr/local/bin/sinko" use-mac --dry-run | grep -q "Nothing to convert" || fail "use-mac did not run"
# diagnose and watch through the real CLI; the stubbed pihole-FTL has no sqlite shell, so the databases are "unreadable"
"$ROOT/usr/local/bin/sinko" diagnose youtube >"$WORK/diagnose.out" 2>&1 || { cat "$WORK/diagnose.out"; fail "diagnose failed"; }
grep -q "Findings, most likely first" "$WORK/diagnose.out" || { cat "$WORK/diagnose.out"; fail "diagnose printed no findings"; }
grep -q "Could not read" "$WORK/diagnose.out" || fail "diagnose did not report the unreadable database"
if "$ROOT/usr/local/bin/sinko" diagnose no-such-service >"$WORK/diagnose2.out" 2>&1; then fail "diagnose accepted an unknown service"; fi
grep -q "unknown service" "$WORK/diagnose2.out" || fail "no message for an unknown service"
: >"$WORK/pihole.log"
SINKO_DNSMASQ_LOG="$WORK/pihole.log" "$ROOT/usr/local/bin/sinko" watch 0.02 >"$WORK/watch.out" 2>&1 || { cat "$WORK/watch.out"; fail "watch failed"; }
grep -q "not using this box for DNS" "$WORK/watch.out" || { cat "$WORK/watch.out"; fail "watch printed no summary"; }

echo "--- the local name and security updates are installed (stubbed apt and systemd)"
grep -q 'apt-get install .*avahi-daemon' "$WORK/calls.log" || fail "avahi-daemon was not installed"
grep -q 'apt-get install .*unattended-upgrades' "$WORK/calls.log" || fail "unattended-upgrades was not installed"
[[ -e "$WORK/units/avahi-daemon.service.enabled" && -e "$WORK/units/avahi-daemon.service.active" ]] || fail "avahi-daemon was not enabled and started"
grep -q 'http://kidsbox.local/' "$WORK/install.out" || { cat "$WORK/install.out"; fail "the summary does not show the .local name"; }
ua="$ROOT/etc/apt/apt.conf.d/52sinko-unattended-upgrades"
[[ -f "$ua" ]] || fail "no unattended-upgrades settings written"
grep -q '^#clear Unattended-Upgrade::Origins-Pattern;$' "$ua" || fail "the package's own origin list is not cleared (apt lists add up)"
# shellcheck disable=SC2016  # apt's macro, literal on purpose
grep -qF 'origin=Debian,codename=${distro_codename}-security,label=Debian-Security' "$ua" || fail "Debian security origin missing"
grep -q 'label=Debian"' "$ua" && fail "an origin other than Debian security is allowed"
grep -q 'Origins-Pattern {' "$ua" || fail "no origin list"
grep -q '^Unattended-Upgrade::Automatic-Reboot "false";$' "$ua" || fail "automatic reboot is not switched off"
grep -q '^APT::Periodic::Unattended-Upgrade "1";$' "$ua" || fail "periodic upgrades are not switched on"
grep -q '^SINKO_MDNS=1$' "$ROOT/etc/sinko/config" || fail "SINKO_MDNS is not saved"
grep -q '^SINKO_OS_UPDATES=1$' "$ROOT/etc/sinko/config" || fail "SINKO_OS_UPDATES is not saved"
echo "    the agent for reaching the box from away is installed, switched on and started (it opens nothing outside until a phone is paired)"
cmp -s "$REPO/systemd/sinko-remote.service" "$ROOT/etc/systemd/system/sinko-remote.service" || fail "sinko-remote.service was not installed as it is"
[[ -e "$WORK/units/sinko-remote.service.enabled" && -e "$WORK/units/sinko-remote.service.active" ]] || fail "sinko-remote.service was not enabled and started"
grep -q '^SINKO_REMOTE=1$' "$ROOT/etc/sinko/config" || fail "SINKO_REMOTE is not saved"
grep -q '^SINKO_RELAY=' "$ROOT/etc/sinko/config" && fail "the default relay was saved (only one somebody chose is)"
[[ "$(grep -c 'apt-get install .*avahi-daemon' "$WORK/calls.log")" == 1 ]] || fail "avahi-daemon installed more than once"
echo "    a box without any time service gets one (it has no battery-backed clock)"
grep -q 'apt-get install .*systemd-timesyncd' "$WORK/calls.log" || fail "no time service was installed on a box that had none"
[[ -e "$WORK/units/systemd-timesyncd.service.enabled" && -e "$WORK/units/systemd-timesyncd.service.active" ]] || fail "systemd-timesyncd was not enabled and started"
grep -q "systemd-timesyncd is on" "$WORK/install.out" || fail "no message about the time service"

echo "--- re-run (update) keeps settings, hostname change replaces host entry"
SINKO_HOSTNAME=kids.home bash "$REPO/install.sh" >"$WORK/install2.out" 2>&1 || { cat "$WORK/install2.out"; fail "second run failed"; }
grep -q '^SINKO_HOSTNAME=kids.home' "$ROOT/etc/sinko/config" || fail "hostname not updated"
grep -q '192.168.1.50 kids.home' "$WORK/ftl.json" || fail "new host missing"
grep -q '192.168.1.9 nas.lan' "$WORK/ftl.json" || fail "user host entry lost"
grep -q 'family.lan' "$WORK/ftl.json" && fail "old host entry left behind"
bash "$REPO/install.sh" >"$WORK/install3.out" 2>&1 || fail "third run failed"
grep -q '^SINKO_HOSTNAME=kids.home' "$ROOT/etc/sinko/config" || fail "saved hostname not kept"
SINKO_HOSTNAME=none bash "$REPO/install.sh" >/dev/null 2>&1 || fail "run without hostname failed"
grep -q 'kids.home' "$WORK/ftl.json" && fail "host entry kept after SINKO_HOSTNAME=none"
grep -q '192.168.1.9 nas.lan' "$WORK/ftl.json" || fail "user host entry lost"

echo "--- an update never takes away what the box runs on (every file arrives by rename), and it keeps the licence texts"
for licence in LICENSE NOTICE lists/LICENSE; do
  [[ -s "$ROOT/opt/sinko/$licence" ]] || fail "/opt/sinko/$licence was not installed (docs/selling.md names it)"
  cmp -s "$REPO/$licence" "$ROOT/opt/sinko/$licence" || fail "/opt/sinko/$licence is not the licence text of the release"
done
[[ -z "$(find "$ROOT" -name '*.sinko-new')" ]] || fail "a temporary file was left behind"
# What an older release had and this one has not goes away, but only after the new files are in place.
echo old >"$ROOT/opt/sinko/lists/retired-service.txt"; echo '#!/bin/sh' >"$ROOT/opt/sinko/tools/build-release.sh"
n_lists="$(find "$REPO/lists" -name '*.txt' | wc -l)"
echo "$n_lists" >"$WORK/tripwire"; rm -f "$WORK/tripwire-hit"
SINKO_HOSTNAME=kids.home bash "$REPO/install.sh" >"$WORK/update.out" 2>&1 || { cat "$WORK/update.out"; fail "the update failed"; }
rm -f "$WORK/tripwire"
[[ ! -e "$WORK/tripwire-hit" ]] || { cat "$WORK/tripwire-hit"; fail "during the update something the box runs on was missing or empty (a power cut then would break it)"; }
[[ ! -e "$ROOT/opt/sinko/lists/retired-service.txt" && ! -e "$ROOT/opt/sinko/tools/build-release.sh" ]] || fail "files of an older release were not removed"
[[ "$(find "$ROOT/opt/sinko/lists" -name '*.txt' | wc -l)" == "$n_lists" ]] || fail "the lists are not the release's lists"
[[ -z "$(find "$ROOT" -name '*.sinko-new')" ]] || fail "a temporary file was left behind by the update"
grep -q '^sync$' "$WORK/calls.log" || fail "nothing was synced to disk before the page folders were swapped"

echo "--- what an interrupted update left behind is cleaned up or repaired by the next run"
echo partial >"$ROOT/opt/sinko/bin/sinko.sinko-new"; echo partial >"$ROOT/etc/systemd/system/sinko.service.sinko-new"
echo partial >"$ROOT/var/www/html/index.html.sinko-new"; mkdir -p "$ROOT/var/www/html/pb.new"; echo partial >"$ROOT/var/www/html/pb.new/app.js"
mv "$ROOT/var/www/html/pb" "$ROOT/var/www/html/pb.old"                  # stopped between the two renames of the page swap
mkdir -p "$ROOT/opt/sinko/.download.AbCdEf" "$ROOT/opt/sinko/src.tmp"; echo partial >"$ROOT/opt/sinko/.download.AbCdEf/sinko.tar.gz"   # a download cut short
SINKO_HOSTNAME=kids.home bash "$REPO/install.sh" >"$WORK/repair1.out" 2>&1 || { cat "$WORK/repair1.out"; fail "the run after an interrupted swap failed"; }
[[ -f "$ROOT/var/www/html/pb/app.js" && "$(cat "$ROOT/var/www/html/pb/version.txt")" == "$(cat "$REPO/VERSION")" ]] || fail "the page was not restored and updated"
[[ ! -e "$ROOT/var/www/html/pb.old" && ! -e "$ROOT/var/www/html/pb.new" && -z "$(find "$ROOT" -name '*.sinko-new')" ]] || fail "leftovers of the interrupted run are still there"
[[ -z "$(find "$ROOT/opt/sinko" -maxdepth 1 \( -name '.download.*' -o -name 'src.tmp' \))" ]] || fail "a cut-short download is still on the box (up to 20 MB each time)"
echo "    the old page folder that was left next to a good one is simply removed"
mkdir -p "$ROOT/var/www/html/pb.old"; echo stale >"$ROOT/var/www/html/pb.old/app.js"
SINKO_HOSTNAME=kids.home bash "$REPO/install.sh" >"$WORK/repair2.out" 2>&1 || fail "the run with a stale pb.old failed"
[[ ! -e "$ROOT/var/www/html/pb.old" && -f "$ROOT/var/www/html/pb/app.js" ]] || fail "a stale pb.old was kept, or the page is missing"

echo "--- the box information file is written once the page is in place, and an older program without the command is no problem"
SRC2="$WORK/src-boxinfo"; mkdir -p "$SRC2"
git -C "$REPO" ls-files -z --cached --others --exclude-standard | tar -C "$REPO" --null -T - -cf - | tar -x -C "$SRC2"
mv "$SRC2/bin/sinko" "$SRC2/bin/sinko-real"
cat >"$SRC2/bin/sinko" <<EOF
#!/usr/bin/env bash
if [[ "\${1:-}" == box-info ]]; then
  echo "\$* page-index=\$(test -s "$ROOT/var/www/html/index.html" && echo yes) page-version=\$(cat "$ROOT/var/www/html/pb/version.txt" 2>/dev/null)" >>"$WORK/boxinfo.calls"
  echo "boxinfo-call \$*" >>"$WORK/calls.log"
  [[ -e "$WORK/boxinfo-fail" ]] && exit 2
  echo '{"v":1}' >"$ROOT/var/www/html/pb/box.json"; exit 0
fi
exec python3 "$SRC2/bin/sinko-real" "\$@"
EOF
chmod +x "$SRC2/bin/sinko"
: >"$WORK/boxinfo.calls"; : >"$WORK/calls.log"
SINKO_SRC="$SRC2" bash "$SRC2/install.sh" >"$WORK/boxinfo1.out" 2>&1 || { cat "$WORK/boxinfo1.out"; fail "install with box-info failed"; }
grep -q "^box-info --write page-index=yes page-version=$(cat "$REPO/VERSION")\$" "$WORK/boxinfo.calls" || { cat "$WORK/boxinfo.calls"; fail "box-info --write was not called after the page was swapped in"; }
[[ -f "$ROOT/var/www/html/pb/box.json" ]] || fail "box.json does not exist from the first minute"
echo "    ... and again at the end, when the settings and the local name it reports are final"
last_write="$(grep -n "^boxinfo-call box-info --write" "$WORK/calls.log" | tail -n1 | cut -d: -f1 || true)"
scheduler_on="$(grep -n '^systemctl enable --quiet sinko.service' "$WORK/calls.log" | tail -n1 | cut -d: -f1 || true)"
if [[ -z "$last_write" || -z "$scheduler_on" ]] || (( last_write < scheduler_on )); then cat "$WORK/calls.log"; fail "box.json was not written again after the scheduler was switched on"; fi
echo "    a failing box-info does not fail the installation"
touch "$WORK/boxinfo-fail"
SINKO_SRC="$SRC2" bash "$SRC2/install.sh" >"$WORK/boxinfo2.out" 2>&1 || { cat "$WORK/boxinfo2.out"; fail "a failing box-info stopped the installation"; }
grep -q "Sinko is ready" "$WORK/boxinfo2.out" || fail "the installation did not finish"
rm -f "$WORK/boxinfo-fail"
[[ -f "$ROOT/var/www/html/pb/box.json" ]] || fail "the existing box.json was lost in the page swap"
rm -rf "$SRC2"
SINKO_HOSTNAME=kids.home bash "$REPO/install.sh" >/dev/null 2>&1 || fail "putting the real program back failed"     # the program under test again

echo "--- Python older than 3.9 stops the installer at once, with one clear line, before anything is changed"
program_before="$(sha256sum "$ROOT/opt/sinko/bin/sinko")"
touch "$WORK/py-old"
if bash "$REPO/install.sh" >"$WORK/pyold.out" 2>&1; then fail "the installer ran on Python 3.8"; fi
rm -f "$WORK/py-old"
grep -q "needs Python 3.9 or newer, and this system has 3.8" "$WORK/pyold.out" || { cat "$WORK/pyold.out"; fail "no clear message about the Python version"; }
[[ "$(grep -c 'Python 3.9' "$WORK/pyold.out")" == 1 ]] || fail "the Python message is not a single line"
[[ "$(sha256sum "$ROOT/opt/sinko/bin/sinko")" == "$program_before" ]] || fail "the installer changed files although Python is too old"

echo "--- a user's own start page is backed up"
echo '<h1>mine</h1>' >"$ROOT/var/www/html/index.html"
SINKO_HOSTNAME=kids.home bash "$REPO/install.sh" >/dev/null 2>&1 || fail "run with custom page failed"
grep -q mine "$ROOT/var/www/html/index.html.pb-backup" || fail "custom page not backed up"
grep -q '192.168.1.50 kids.home' "$WORK/ftl.json" || fail "host entry not added back"

echo "--- bad input is rejected"
if SINKO_HOSTNAME='bad name;rm' bash "$REPO/install.sh" >/dev/null 2>&1; then fail "bad hostname accepted"; fi

echo "--- Pi-hole v5 (no pihole.toml) is refused, not overwritten"
mv "$ROOT/etc/pihole/pihole.toml" "$WORK/toml.bak"
if bash "$REPO/install.sh" >"$WORK/v5.out" 2>&1; then fail "v5 install accepted"; fi
grep -q 'older than v6' "$WORK/v5.out" || { cat "$WORK/v5.out"; fail "no v5 message"; }
[[ ! -e "$ROOT/etc/pihole/pihole.toml" ]] || fail "v6 settings written over a v5 install"
mv "$WORK/toml.bak" "$ROOT/etc/pihole/pihole.toml"

echo "--- the one-liner path: install.sh arrives on stdin, clones SINKO_REPO and runs itself again"
THROW="$WORK/throwaway"; mkdir -p "$THROW"
git -C "$REPO" ls-files -z --cached --others --exclude-standard | tar -C "$REPO" --null -T - -cf - | tar -x -C "$THROW"
mkdir -p "$THROW/tools"; printf '#!/bin/sh\n' >"$THROW/tools/build-release.sh"    # a development tool: it must not end up on a box
git -C "$THROW" init -q -b master && git -C "$THROW" add -A && git -C "$THROW" -c user.name=t -c user.email=t@t commit -qm test
LOG="$ROOT/var/log/sinko-install.log"
rm -rf "$ROOT/opt/sinko/src"
cat >"$STUBS/git" <<EOF
#!/usr/bin/env bash
[[ "\${1:-}" == clone ]] && echo "git \$* proto=\${GIT_ALLOW_PROTOCOL:-unset}" >>"$WORK/git.log"
exec "$(command -v git)" "\$@"
EOF
chmod +x "$STUBS/git"; : >"$WORK/git.log"
SINKO_REPO="file://$THROW" SINKO_REF=master bash <"$REPO/install.sh" >"$WORK/piped.out" 2>&1 || { cat "$WORK/piped.out"; fail "piped install.sh failed"; }
rm -f "$STUBS/git"
grep -q "proto=https:ssh:file" "$WORK/git.log" || { cat "$WORK/git.log"; fail "the developer path did not limit the transfer protocols (a redirect to plain http would be followed)"; }
if GIT_ALLOW_PROTOCOL=https:ssh:file git clone --quiet http://127.0.0.1:9/none "$WORK/no-clone" >"$WORK/git-http.out" 2>&1; then fail "a clone over plain http worked with the limit set"; fi
grep -q "not allowed" "$WORK/git-http.out" || { cat "$WORK/git-http.out"; fail "the protocol limit does not make the transfer refuse plain http (this version does not know it?)"; }
grep -q "Starting the installer from the downloaded version" "$WORK/piped.out" || fail "the piped run did not start the downloaded installer"
grep -q "Installing version $(cat "$REPO/VERSION") from $ROOT/opt/sinko/src" "$WORK/piped.out" || fail "the downloaded copy was not the one installed"
grep -q "Sinko is ready" "$WORK/piped.out" || fail "the piped run did not finish"
[[ -x "$ROOT/opt/sinko/tools/seal.sh" && -x "$ROOT/opt/sinko/tools/firstboot.sh" ]] || fail "the image tools were not installed from the developer path"
[[ ! -e "$ROOT/opt/sinko/tools/build-release.sh" ]] || fail "a development tool was installed on the box"
[[ -f "$ROOT/etc/systemd/system/sinko-firstboot.service" && ! -e "$WORK/units/sinko-firstboot.service.enabled" ]] || fail "the first-start unit must be installed and not enabled"
grep -q "Starting the installer from the downloaded version" "$LOG" || fail "the install log lost the start of the piped run"
grep -q "Installing version" "$LOG" || fail "the install log lost the rest of the piped run (re-exec lost the log copy)"

echo "--- a generated parent password never reaches the install log, and Pi-hole really has it"
LOG="$ROOT/var/log/sinko-install.log"
printf '  Password:      OLD-OLD-OLD-OLD   (written by an older version)\n' >>"$LOG"
chmod 644 "$LOG"
mock_set_password ""                            # Pi-hole has no password: the installer generates one (on a new installation)
new_installation() { rm -f "$ROOT/etc/systemd/system/sinko.service"; }   # no scheduler unit yet: a box that has never run Sinko
echo "    without a terminal"
new_installation
SINKO_TTY="$WORK/no-such-dir/tty" bash "$REPO/install.sh" >"$WORK/pw1.out" 2>&1 || { cat "$WORK/pw1.out"; fail "install without a password failed"; }
PWFILE="$ROOT/etc/sinko/initial-password"
pw1="$(cat "$PWFILE")"
[[ ${#pw1} -ge 8 ]] || fail "no password was generated"
mock_password_works "$pw1" || fail "Pi-hole does not accept the generated password"
grep -q 'pihole setpassword' "$WORK/calls.log" && fail "the password was given to Pi-hole on a command line (visible to every local user) although its API took it"
grep -qF "$pw1" "$LOG" && fail "generated password is in the install log"
grep -qF "$pw1" "$WORK/pw1.out" && fail "generated password was printed to stdout"
[[ "$(stat -c %a "$LOG")" == 600 ]] || fail "install log mode is $(stat -c %a "$LOG"), expected 600"
grep -q 'OLD-OLD-OLD-OLD' "$LOG" && fail "password line from an older version was not scrubbed"
grep -q 'Installing version' "$LOG" || fail "this run's output is missing from the log (scrubbed file swapped under tee?)"
[[ "$(stat -c %a "$PWFILE")" == 600 ]] || fail "initial-password mode is $(stat -c %a "$PWFILE"), expected 600"
grep -q "$PWFILE" "$WORK/pw1.out" || fail "the path of the saved password was not shown"
echo "    with a terminal"
rm -f "$PWFILE"; : >"$WORK/fake_tty"
mock_set_password ""
new_installation
SINKO_TTY="$WORK/fake_tty" bash "$REPO/install.sh" >"$WORK/pw2.out" 2>&1 || { cat "$WORK/pw2.out"; fail "install with a terminal failed"; }
pw2="$(sed -n 's/.*Parent password: \([^ ]*\).*/\1/p' "$WORK/fake_tty" | tail -1)"
[[ -n "$pw2" && "$pw2" != "$pw1" ]] || fail "second run did not generate a new password"
mock_password_works "$pw2" || fail "Pi-hole does not accept the password that was shown"
grep -qF "$pw2" "$LOG" && fail "generated password is in the install log (terminal run)"
grep -qF "$pw2" "$WORK/pw2.out" && fail "generated password was printed to stdout (terminal run)"
[[ ! -e "$PWFILE" ]] || fail "password file written although a terminal was available"
[[ "$(stat -c %a "$LOG")" == 600 ]] || fail "install log mode changed"

echo "    a run that fails after the password was set still hands it over (the next run would only 'keep the existing password')"
rm -f "$PWFILE"
mock_set_password ""
new_installation
touch "$WORK/pihole-g-fail"
if SINKO_TTY="$WORK/no-such-dir/tty" bash "$REPO/install.sh" >"$WORK/pw2b.out" 2>&1; then fail "a failing gravity run was ignored"; fi
rm -f "$WORK/pihole-g-fail"
[[ -s "$PWFILE" && "$(stat -c %a "$PWFILE")" == 600 ]] || { cat "$WORK/pw2b.out"; fail "the generated password was lost when the run failed after it was set"; }
mock_password_works "$(cat "$PWFILE")" || fail "the saved password is not the one Pi-hole has"
grep -qF "$(cat "$PWFILE")" "$LOG" "$WORK/pw2b.out" && fail "the generated password reached the log or the output (failed run)"
rm -f "$PWFILE"; : >"$WORK/fake_tty"
mock_set_password ""
new_installation
touch "$WORK/pihole-g-fail"
if SINKO_TTY="$WORK/fake_tty" bash "$REPO/install.sh" >"$WORK/pw2c.out" 2>&1; then fail "a failing gravity run was ignored (terminal)"; fi
rm -f "$WORK/pihole-g-fail"
pw2c="$(sed -n 's/.*Parent password: \([^ ]*\).*/\1/p' "$WORK/fake_tty" | tail -1)"
[[ -n "$pw2c" ]] || fail "the generated password was not shown when the run failed after it was set (terminal)"
mock_password_works "$pw2c" || fail "the password that was shown after the failed run is not the one Pi-hole has"
[[ ! -e "$PWFILE" ]] || fail "password file written although a terminal was available (failed run)"
echo "    an update never chooses a password: a box that waits for its parent (welcome screen) stays that way"
bash "$REPO/install.sh" >"$WORK/pw2d0.out" 2>&1 || { cat "$WORK/pw2d0.out"; fail "the run that completes the installation failed"; }
[[ -f "$ROOT/etc/systemd/system/sinko.service" ]] || fail "test setup: no scheduler unit, so this is not an update"
mock_set_password ""
rm -f "$PWFILE"
SINKO_TTY="$WORK/no-such-dir/tty" bash "$REPO/install.sh" >"$WORK/pw2d.out" 2>&1 || { cat "$WORK/pw2d.out"; fail "an update on a box without a password failed"; }
grep -q "This box has no parent password yet" "$WORK/pw2d.out" || fail "no note that the box still waits for its parent"
[[ ! -e "$PWFILE" ]] || fail "an update saved a password nobody can read (a ready-made box has no login)"
rc=0; "$ROOT/usr/local/bin/sinko" password-state || rc=$?
[[ "$rc" == 3 ]] || fail "an update set a password on a box that had none (rc=$rc): the parent would be locked out of the welcome screen"
grep -q "Password set" "$WORK/pw2d.out" && fail "an update claims to have set a password"
echo "    ... unless somebody is there to be asked, or gives one"
printf '%s\n%s\n' "Chosen-Pass-2024" "Chosen-Pass-2024" >"$WORK/answer"
env -u SINKO_NONINTERACTIVE SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/pw2e.out" 2>&1 || { cat "$WORK/pw2e.out"; fail "an interactive update failed"; }
mock_password_works "Chosen-Pass-2024" || fail "an interactive update did not set the password that was typed"
mock_set_password ""
SINKO_PASSWORD="Given-Update-2024" bash "$REPO/install.sh" >"$WORK/pw2f.out" 2>&1 || { cat "$WORK/pw2f.out"; fail "an update with a given password failed"; }
mock_password_works "Given-Update-2024" || fail "an update did not set the password it was given"

echo "--- a password given in the environment: used, kept out of every program's environment, arguments and the log"
mock_set_password ""
rm -f "$WORK/password-in-env"
GIVEN="Given-Pass-2024"
SINKO_PASSWORD="$GIVEN" bash "$REPO/install.sh" >"$WORK/pw3.out" 2>&1 || { cat "$WORK/pw3.out"; fail "install with SINKO_PASSWORD failed"; }
mock_password_works "$GIVEN" || fail "Pi-hole does not have the password that was given"
[[ ! -e "$WORK/password-in-env" ]] || { cat "$WORK/password-in-env"; fail "SINKO_PASSWORD was still in the environment of a program the installer started"; }
grep -q 'pihole setpassword' "$WORK/calls.log" && fail "the given password was passed on a command line"
grep -qF "$GIVEN" "$LOG" "$WORK/pw3.out" "$WORK/calls.log" && fail "the given password reached the log, the output or a command line"
echo "    the legacy variable (PB_PASSWORD) too, and a password that is too short or has control characters is refused"
mock_set_password ""
rm -f "$WORK/password-in-env"
PB_PASSWORD="Legacy-Pass-2024" bash "$REPO/install.sh" >"$WORK/pw4.out" 2>&1 || { cat "$WORK/pw4.out"; fail "install with PB_PASSWORD failed"; }
mock_password_works "Legacy-Pass-2024" || fail "PB_PASSWORD was not used"
[[ ! -e "$WORK/password-in-env" ]] || fail "PB_PASSWORD was still in the environment of a program the installer started"
if SINKO_PASSWORD=$'abcdefgh\nijkl' bash "$REPO/install.sh" >"$WORK/pw5.out" 2>&1; then fail "a password with a line break was accepted"; fi
grep -q "control characters" "$WORK/pw5.out" || fail "no message for a password with a line break"
echo "    when the API route does not end with a password in Pi-hole, Pi-hole's own command is the fallback"
mock_set_password ""
mock_auth false                                 # the mock stays open whatever is set: the check after the API call fails
: >"$WORK/calls.log"
SINKO_PASSWORD="Fallback-Pass-2024" bash "$REPO/install.sh" >"$WORK/pw6.out" 2>&1 || { cat "$WORK/pw6.out"; fail "the fallback did not work"; }
grep -q 'pihole setpassword Fallback-Pass-2024' "$WORK/calls.log" || fail "Pi-hole's own command was not used as the fallback"
grep -q "Pi-hole's API did not take the password" "$WORK/pw6.out" || fail "the fallback is silent"
grep -qF "Fallback-Pass-2024" "$LOG" "$WORK/pw6.out" && fail "the password reached the log or the output (fallback)"
mock_auth true
echo "    a Pi-hole that already has a password does not take one through the API (FTL refuses a command-line session): Pi-hole's own command is used, and it says so"
mock_set_password "Old-Password-2024"
: >"$WORK/calls.log"
SINKO_PASSWORD="New-Password-2024" bash "$REPO/install.sh" >"$WORK/pw7.out" 2>&1 || { cat "$WORK/pw7.out"; fail "install with a given password on a Pi-hole that has one failed"; }
grep -q 'pihole setpassword New-Password-2024' "$WORK/calls.log" || { cat "$WORK/calls.log"; fail "Pi-hole's own command was not used for a Pi-hole that already has a password"; }
grep -q "it only does while Pi-hole has none" "$WORK/pw7.out" || fail "the note does not say why Pi-hole's own command is used"
mock_password_works "Old-Password-2024" || fail "the password was changed through the API by a session that is not allowed to (the stub of pihole setpassword changes nothing)"
grep -qF "New-Password-2024" "$LOG" "$WORK/pw7.out" && fail "the password reached the log or the output (existing password)"
mock_set_password test                          # the password the rest of this test file signs in with
echo "    the header of install.sh says exactly this (the documents repeat it)"
head -n 45 "$REPO/install.sh" >"$WORK/header.txt"
for said in "has no password yet" "already has a password" "pihole setpassword" "in that program's arguments"; do
  grep -q "$said" "$WORK/header.txt" || fail "the header does not say which Pi-hole gets the password through the API and which one through the command line ('$said' is missing)"
done

echo "--- the counter question: asked once, only when somebody can answer, nothing saved when nobody was asked"
conf="$ROOT/etc/sinko/config"
forget_answer() { sed -i '/^SINKO_TELEMETRY=/d' "$conf"; }
forget_answer
bash "$REPO/install.sh" >"$WORK/t1.out" 2>&1 || { cat "$WORK/t1.out"; fail "non-interactive run failed"; }
grep -q '^SINKO_TELEMETRY=' "$conf" && fail "an answer was saved although nobody was asked"
grep -q "Count this box" "$WORK/t1.out" && fail "a non-interactive run asked the question"
echo y >"$WORK/answer"
SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/t2.out" 2>&1 || fail "run with SINKO_NONINTERACTIVE=1 failed"
grep -q "Count this box" "$WORK/t2.out" && fail "SINKO_NONINTERACTIVE=1 did not stop the question"
grep -q '^SINKO_TELEMETRY=' "$conf" && fail "an answer was saved although SINKO_NONINTERACTIVE=1"
echo "    SINKO_TELEMETRY=1|0 answers without asking and is saved"
SINKO_TELEMETRY=1 bash "$REPO/install.sh" >"$WORK/t3.out" 2>&1 || fail "run with SINKO_TELEMETRY=1 failed"
grep -q '^SINKO_TELEMETRY=1$' "$conf" || fail "SINKO_TELEMETRY=1 was not saved"
grep -q "Count this box" "$WORK/t3.out" && fail "asked although SINKO_TELEMETRY was given"
echo "    an answer already saved survives later non-interactive runs (updates)"
bash "$REPO/install.sh" >"$WORK/t4.out" 2>&1 || fail "update run failed"
grep -q '^SINKO_TELEMETRY=1$' "$conf" || fail "the saved answer was lost by an update"
SINKO_TELEMETRY=0 bash "$REPO/install.sh" >"$WORK/t5.out" 2>&1 || fail "run with SINKO_TELEMETRY=0 failed"
grep -q '^SINKO_TELEMETRY=0$' "$conf" || fail "SINKO_TELEMETRY=0 did not replace the answer"
if SINKO_TELEMETRY=maybe bash "$REPO/install.sh" >"$WORK/t6.out" 2>&1; then fail "SINKO_TELEMETRY=maybe accepted"; fi
grep -q "SINKO_TELEMETRY must be 1" "$WORK/t6.out" || fail "no message for a bad SINKO_TELEMETRY"
echo "    interactive, but this build has no counter address (config, environment and the built-in default are all empty): not asked, nothing said, nothing saved"
forget_answer; sed -i '/^SINKO_TELEMETRY_URL=/d' "$conf"
NOCOUNTER="$(src_copy nocounter)"
sed -i 's|^TELEMETRY_URL = .*|TELEMETRY_URL = ""|' "$NOCOUNTER/bin/sinko"
grep -q '^TELEMETRY_URL = ""' "$NOCOUNTER/bin/sinko" || fail "test setup: the built-in counter address constant was not found in bin/sinko (the installer reads it through the program)"
echo y >"$WORK/answer"
env -u SINKO_NONINTERACTIVE SINKO_SRC="$NOCOUNTER" SINKO_TTY="$WORK/answer" bash "$NOCOUNTER/install.sh" >"$WORK/t6a.out" 2>&1 || { cat "$WORK/t6a.out"; fail "interactive run without a counter address failed"; }
grep -q "Count this box\|Anonymous counter\|will be counted" "$WORK/t6a.out" && fail "the counter question was asked (or the counter mentioned) although no counter address is set up"
grep -q '^SINKO_TELEMETRY=' "$conf" && fail "an answer was saved although nobody was asked"
echo "    ... the built-in address of the release counts (what releasing.md puts into bin/sinko), and so does one that was saved"
BUILTIN="$(src_copy builtin)"
sed -i 's|^TELEMETRY_URL = .*|TELEMETRY_URL = "https://counter.example.org"|' "$BUILTIN/bin/sinko"
env -u SINKO_NONINTERACTIVE SINKO_SRC="$BUILTIN" SINKO_TTY="$WORK/answer" bash "$BUILTIN/install.sh" >"$WORK/t6b.out" 2>&1 || { cat "$WORK/t6b.out"; fail "interactive run with a built-in counter address failed"; }
grep -q "Count this box in the anonymous number of Sinko boxes online? \[Y/n\]" "$WORK/t6b.out" || fail "the question was not asked although the release has a counter address built in"
grep -q '^SINKO_TELEMETRY=1$' "$conf" || fail "the answer was not saved"
grep -q '^SINKO_TELEMETRY_URL=' "$conf" && fail "the built-in address was copied into the settings (it must keep following the release)"
echo "    ... but a built-in address the program would never use (not https) is no address"
forget_answer
sed -i 's|^TELEMETRY_URL = .*|TELEMETRY_URL = "http://counter.example.org"|' "$BUILTIN/bin/sinko"
env -u SINKO_NONINTERACTIVE SINKO_SRC="$BUILTIN" SINKO_TTY="$WORK/answer" bash "$BUILTIN/install.sh" >"$WORK/t6c.out" 2>&1 || fail "interactive run with an unusable built-in address failed"
grep -q "Count this box" "$WORK/t6c.out" && fail "asked although the built-in address is not one the program would send to"
grep -q '^SINKO_TELEMETRY=' "$conf" && fail "an answer was saved although nobody was asked"
echo "    interactive: asked with a description and a pointer to docs/privacy.md; default is yes, and n is no"
forget_answer
echo y >"$WORK/answer"
env -u SINKO_NONINTERACTIVE SINKO_TELEMETRY_URL=https://counter.example.org SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/t7.out" 2>&1 || { cat "$WORK/t7.out"; fail "interactive run failed"; }
grep -q "Count this box in the anonymous number of Sinko boxes online? \[Y/n\]" "$WORK/t7.out" || fail "the question was not asked"
grep -q "docs/privacy.md" "$WORK/t7.out" || fail "no pointer to docs/privacy.md"
grep -q '^SINKO_TELEMETRY=1$' "$conf" || fail "the answer yes was not saved"
env -u SINKO_NONINTERACTIVE SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/t8.out" 2>&1 || fail "second interactive run failed"
grep -q "Count this box" "$WORK/t8.out" && fail "asked again although the box was already answered"
forget_answer
echo >"$WORK/answer"                                   # just Enter
env -u SINKO_NONINTERACTIVE SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/t9.out" 2>&1 || fail "run answering with Enter failed"
grep -q '^SINKO_TELEMETRY=1$' "$conf" || fail "Enter (the default) did not save yes"
forget_answer
echo n >"$WORK/answer"
env -u SINKO_NONINTERACTIVE SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/t9n.out" 2>&1 || fail "run answering n failed"
grep -q '^SINKO_TELEMETRY=0$' "$conf" || fail "n did not save no"
forget_answer
: >"$WORK/answer"                                      # the terminal gives no answer at all (Ctrl-D)
env -u SINKO_NONINTERACTIVE SINKO_TTY="$WORK/answer" bash "$REPO/install.sh" >"$WORK/t10.out" 2>&1 || fail "run without an answer failed"
grep -q '^SINKO_TELEMETRY=' "$conf" && fail "a missing answer was saved as an answer"
grep -q "No answer" "$WORK/t10.out" || fail "no hint that the page asks later"
echo "    a counter address that was set is kept, and must be a web address"
SINKO_TELEMETRY_URL=https://counter.example.org bash "$REPO/install.sh" >"$WORK/t11.out" 2>&1 || fail "run with SINKO_TELEMETRY_URL failed"
bash "$REPO/install.sh" >"$WORK/t12.out" 2>&1 || fail "update failed"
grep -q '^SINKO_TELEMETRY_URL=https://counter.example.org$' "$conf" || fail "SINKO_TELEMETRY_URL was not kept"
if SINKO_TELEMETRY_URL='javascript:alert(1)' bash "$REPO/install.sh" >"$WORK/t13.out" 2>&1; then fail "a bad SINKO_TELEMETRY_URL was accepted"; fi
for plain in http://counter.example.org http://127.0.0.1.example.org/x http://localhost@example.org/x; do
  if SINKO_TELEMETRY_URL="$plain" bash "$REPO/install.sh" >"$WORK/t14.out" 2>&1; then fail "the plain-http counter address $plain was accepted"; fi
  grep -q "must be an https:// address" "$WORK/t14.out" || fail "no message for the plain-http counter address $plain"
done
SINKO_TELEMETRY_URL=http://127.0.0.1:9 bash "$REPO/install.sh" >"$WORK/t15.out" 2>&1 || fail "http to this machine itself (a test server) was refused"
sed -i '/^SINKO_TELEMETRY_URL=/d' "$conf"

echo "--- packages that are already there are left alone, and the switches stay where they were put"
: >"$WORK/calls.log"
rm -f "$ua"
bash "$REPO/install.sh" >"$WORK/e1.out" 2>&1 || { cat "$WORK/e1.out"; fail "run with the packages present failed"; }
grep -q 'apt-get install' "$WORK/calls.log" && fail "installed a package that was already installed"
[[ ! -e "$ua" ]] || fail "rewrote the settings of an unattended-upgrades that was already installed"
grep -q "already installed (left as it is)" "$WORK/e1.out" || fail "no note about avahi"
grep -q 'try-reload-or-restart avahi' "$WORK/calls.log" && fail "avahi was asked to reload although the announcement did not change"
grep -q "already set up (left as they are)" "$WORK/e1.out" || fail "no note about the automatic updates"
echo "    avahi that is not running: no .local line in the summary"
rm -f "$WORK/units/avahi-daemon.service.active"
bash "$REPO/install.sh" >"$WORK/e1b.out" 2>&1 || fail "run with avahi stopped failed"
grep -q '\.local/' "$WORK/e1b.out" && fail "the summary shows a .local name although avahi is not running"
echo "    SINKO_MDNS=0 and SINKO_OS_UPDATES=0 install nothing and are remembered"
sed -i '/^avahi-daemon$/d; /^unattended-upgrades$/d' "$WORK/dpkg-installed"
: >"$WORK/calls.log"
[[ -f "$svc" ]] || fail "test setup: the announcement should be there before SINKO_MDNS=0"
SINKO_MDNS=0 SINKO_OS_UPDATES=0 bash "$REPO/install.sh" >"$WORK/e2.out" 2>&1 || fail "run with both switches off failed"
[[ ! -e "$svc" ]] || fail "the announcement for the app stayed although SINKO_MDNS=0"
grep -q "announcement for the Sinko app was removed" "$WORK/e2.out" || fail "no message that the announcement was removed"
grep -q 'systemctl --no-block try-reload-or-restart avahi-daemon.service' "$WORK/calls.log" || fail "avahi was not asked to withdraw the announcement"
echo '<service-group><!-- the owner own --></service-group>' >"$svc"
bash "$REPO/install.sh" >"$WORK/e3.out" 2>&1 || fail "run after switching off failed"
grep -q 'the owner own' "$svc" || fail "a file of that name that the installer did not write was removed"
rm -f "$svc"
grep -q 'apt-get install' "$WORK/calls.log" && fail "installed a package although the switch is off (or forgot it)"
grep -q '^SINKO_MDNS=0$' "$ROOT/etc/sinko/config" || fail "SINKO_MDNS=0 was not remembered"
grep -q '^SINKO_OS_UPDATES=0$' "$ROOT/etc/sinko/config" || fail "SINKO_OS_UPDATES=0 was not remembered"
echo "    SINKO_REMOTE=0 takes the agent out and is remembered; its folder (the key, the phones) stays; SINKO_RELAY is checked and kept"
mkdir -p "$ROOT/etc/sinko/remote" && echo key >"$ROOT/etc/sinko/remote/box.key"
SINKO_REMOTE=0 bash "$REPO/install.sh" >"$WORK/r0.out" 2>&1 || { cat "$WORK/r0.out"; fail "run with SINKO_REMOTE=0 failed"; }
[[ ! -e "$ROOT/etc/systemd/system/sinko-remote.service" && ! -e "$WORK/units/sinko-remote.service.enabled" && ! -e "$WORK/units/sinko-remote.service.active" ]] \
  || fail "the agent's unit stayed although SINKO_REMOTE=0"
grep -q '^SINKO_REMOTE=0$' "$ROOT/etc/sinko/config" || fail "SINKO_REMOTE=0 was not remembered"
[[ -f "$ROOT/etc/sinko/remote/box.key" ]] || fail "switching the agent off deleted its folder (pairing again would be needed)"
if SINKO_RELAY=https://relay.example bash "$REPO/install.sh" >"$WORK/r1.out" 2>&1; then fail "an https:// relay was accepted"; fi
grep -q "SINKO_RELAY .* must be a wss:// address" "$WORK/r1.out" || fail "no message for a bad SINKO_RELAY"
SINKO_REMOTE=1 SINKO_RELAY=wss://relay.example bash "$REPO/install.sh" >"$WORK/r2.out" 2>&1 || { cat "$WORK/r2.out"; fail "run with SINKO_REMOTE=1 failed"; }
[[ -e "$WORK/units/sinko-remote.service.enabled" ]] || fail "SINKO_REMOTE=1 did not switch the agent on again"
grep -q '^SINKO_RELAY=wss://relay.example$' "$ROOT/etc/sinko/config" || fail "a chosen relay was not kept"
[[ ! -e "$ua" ]] || fail "settings written although the switch is off"
if SINKO_MDNS=maybe bash "$REPO/install.sh" >"$WORK/e4.out" 2>&1; then fail "SINKO_MDNS=maybe accepted"; fi
grep -q "SINKO_MDNS must be 1 or 0" "$WORK/e4.out" || fail "no message for a bad SINKO_MDNS"
echo "    when apt cannot install them the installation still succeeds, with a warning"
touch "$WORK/apt-fail"
SINKO_MDNS=1 SINKO_OS_UPDATES=1 bash "$REPO/install.sh" >"$WORK/e5.out" 2>&1 || { cat "$WORK/e5.out"; fail "a failing apt broke the installation"; }
grep -q "Could not install avahi-daemon" "$WORK/e5.out" || fail "no warning about avahi"
grep -q "Could not install unattended-upgrades" "$WORK/e5.out" || fail "no warning about unattended-upgrades"
grep -q "Sinko is ready" "$WORK/e5.out" || fail "the installation did not finish"
[[ ! -e "$ua" ]] || fail "settings written although the package is not installed"
rm -f "$WORK/apt-fail"
echo "    a failing 'apt-get update' alone (one package source unreachable) does not stop installing a package apt has"
touch "$WORK/apt-update-fail"
SINKO_MDNS=1 SINKO_OS_UPDATES=1 bash "$REPO/install.sh" >"$WORK/e5b.out" 2>&1 || { cat "$WORK/e5b.out"; fail "a failing apt-get update broke the installation"; }
grep -q "apt could not refresh all its package lists" "$WORK/e5b.out" || fail "no hint that a package source failed"
grep -qx 'avahi-daemon' "$WORK/dpkg-installed" || { cat "$WORK/e5b.out"; fail "avahi-daemon was not installed although apt has it"; }
grep -q "Installed avahi-daemon" "$WORK/e5b.out" || fail "no message that avahi-daemon was installed"
rm -f "$ua"
echo "    ... and a package that apt has no version of is reported, not forced"
sed -i '/^avahi-daemon$/d; /^unattended-upgrades$/d' "$WORK/dpkg-installed"
touch "$WORK/apt-nocandidate"
SINKO_MDNS=1 SINKO_OS_UPDATES=1 bash "$REPO/install.sh" >"$WORK/e5c.out" 2>&1 || { cat "$WORK/e5c.out"; fail "a missing package broke the installation"; }
grep -q "Could not install avahi-daemon" "$WORK/e5c.out" || fail "no warning that avahi-daemon is not available"
grep -qx 'avahi-daemon' "$WORK/dpkg-installed" && fail "avahi-daemon was installed although apt has no version of it"
rm -f "$WORK/apt-update-fail" "$WORK/apt-nocandidate"
echo "    Ubuntu has its own security origin"
printf 'PRETTY_NAME="Ubuntu 24.04"\nID=ubuntu\nID_LIKE=debian\n' >"$WORK/os-release"
bash "$REPO/install.sh" >"$WORK/e6.out" 2>&1 || fail "run on Ubuntu failed"
# shellcheck disable=SC2016  # apt's macro, literal on purpose
grep -qF 'origin=Ubuntu,codename=${distro_codename}-security,label=Ubuntu' "$ua" || { cat "$ua"; fail "no Ubuntu security origin"; }
grep -q 'origin=Debian' "$ua" && fail "Debian origins on Ubuntu"
grep -q 'http://kidsbox.local/' "$WORK/e6.out" || fail "avahi was installed again but the .local name is not shown"

echo "--- a box whose owner chose another language still gets its packages (apt prints its labels in that language)"
for lang in de_DE.UTF-8 ar_BH.UTF-8; do
  sed -i '/^avahi-daemon$/d; /^unattended-upgrades$/d; /^git$/d' "$WORK/dpkg-installed"
  rm -f "$ua"; : >"$WORK/calls.log"
  LANG="$lang" LANGUAGE="${lang%%_*}" bash "$REPO/install.sh" >"$WORK/loc.out" 2>&1 || { cat "$WORK/loc.out"; fail "install failed under the locale $lang"; }
  grep -q 'apt-get install .* git$' "$WORK/calls.log" || fail "$lang: a missing git was not installed (the candidate was not found)"
  grep -q 'apt-get install .*avahi-daemon' "$WORK/calls.log" || fail "$lang: avahi-daemon was not installed"
  grep -q 'apt-get install .*unattended-upgrades' "$WORK/calls.log" || fail "$lang: unattended-upgrades was not installed"
  grep -q "Could not install" "$WORK/loc.out" && fail "$lang: 'Could not install' although apt has the packages"
  [[ -f "$ua" ]] || fail "$lang: no security-update settings were written"
done
echo "    ... and apt really is asked in the C locale, not in the user's"
grep -q '^apt-cache policy' "$WORK/calls.log" || fail "test setup: apt-cache was not asked"

echo "--- a package that was removed but not purged ('apt remove') is installed again, not taken for installed"
sed -i '/^avahi-daemon$/d; /^unattended-upgrades$/d; /^curl$/d' "$WORK/dpkg-installed"
printf '%s\n' avahi-daemon unattended-upgrades curl >"$WORK/dpkg-configfiles"
dpkg -s avahi-daemon >/dev/null 2>&1 || fail "test setup: dpkg -s must answer 0 for a package whose configuration files are left (the real one does)"
[[ "$(dpkg-query -W -f='${Status}' avahi-daemon)" == "deinstall ok config-files" ]] || fail "test setup: the stub does not report the state"
rm -f "$ua"; : >"$WORK/calls.log"
bash "$REPO/install.sh" >"$WORK/cf.out" 2>&1 || { cat "$WORK/cf.out"; fail "install with packages in the config-files state failed"; }
grep -q 'apt-get install .* curl$' "$WORK/calls.log" || fail "curl (removed, configuration kept) was taken for installed"
grep -q 'apt-get install .*avahi-daemon' "$WORK/calls.log" || fail "avahi-daemon (removed, configuration kept) was taken for installed: the box would have no .local name for good"
grep -q 'apt-get install .*unattended-upgrades' "$WORK/calls.log" || fail "unattended-upgrades (removed, configuration kept) was taken for installed: no security updates for good"
grep -q "avahi-daemon is already installed\|Automatic updates are already set up" "$WORK/cf.out" && fail "'already installed' for packages that were removed"
[[ -f "$ua" && ! -s "$WORK/dpkg-configfiles" ]] || fail "the packages were not brought back"

echo "--- free disk space: 1 GB for a first installation, 200 MB for an update or a rollback; a refusal exits with 75 and changes nothing"
program_before="$(sha256sum "$ROOT/opt/sinko/bin/sinko")"
echo "    an update on a card with 488 MB free works (it only replaces a few MB, and the rollback that follows a failure must work too)"
echo 500000 >"$WORK/df-free-kb"
bash "$REPO/install.sh" >"$WORK/disk1.out" 2>&1 || { cat "$WORK/disk1.out"; fail "an update with 488 MB free was refused"; }
grep -q "Disk space: 488 MB free" "$WORK/disk1.out" || fail "the free space is not shown"
echo "    ... but not with 146 MB"
echo 150000 >"$WORK/df-free-kb"
rc=0; bash "$REPO/install.sh" >"$WORK/disk2.out" 2>&1 || rc=$?
[[ "$rc" == 75 ]] || { cat "$WORK/disk2.out"; fail "the refusal for lack of disk space exited with $rc, not 75 (the update engine tells it apart by that)"; }
grep -q "At least 200 MB of free disk space is needed to update Sinko, and this device has 146 MB" "$WORK/disk2.out" || fail "no clear message for the update"
grep -q "Nothing was changed" "$WORK/disk2.out" || fail "the message does not say that nothing was changed"
[[ "$(sha256sum "$ROOT/opt/sinko/bin/sinko")" == "$program_before" ]] || fail "files were changed although the disk space was refused"
echo "    a first installation (no scheduler unit yet) needs 1 GB: 488 MB are refused, and 1.4 GB are enough"
rm -f "$ROOT/etc/systemd/system/sinko.service"
echo 500000 >"$WORK/df-free-kb"
rc=0; bash "$REPO/install.sh" >"$WORK/disk3.out" 2>&1 || rc=$?
[[ "$rc" == 75 ]] || { cat "$WORK/disk3.out"; fail "a first installation with 488 MB free exited with $rc, not 75"; }
grep -q "At least 1 GB of free disk space is needed to install Pi-hole and Sinko, and this device has 488 MB" "$WORK/disk3.out" || fail "no clear message for the first installation"
[[ ! -e "$ROOT/etc/systemd/system/sinko.service" ]] || fail "a refused first installation changed the box"
echo 1500000 >"$WORK/df-free-kb"
bash "$REPO/install.sh" >"$WORK/disk4.out" 2>&1 || { cat "$WORK/disk4.out"; fail "a first installation with 1.4 GB free was refused"; }
rm -f "$WORK/df-free-kb"

echo "--- the clock: a time service that is there is left alone; one that is installed but switched off is not replaced; with none, one is installed"
rm -f "$WORK"/units/systemd-timesyncd.service.*; sed -i '/^systemd-timesyncd$/d' "$WORK/dpkg-installed"
touch "$WORK/units/chrony.service.enabled"; : >"$WORK/calls.log"
bash "$REPO/install.sh" >"$WORK/clock1.out" 2>&1 || { cat "$WORK/clock1.out"; fail "install next to a working chrony failed"; }
grep -q 'apt-get install .*systemd-timesyncd\|^systemctl enable .*systemd-timesyncd' "$WORK/calls.log" && fail "systemd-timesyncd was installed next to a working chrony (it would remove it)"
grep -q "kept right by chrony" "$WORK/clock1.out" || fail "no note that chrony keeps the clock"
rm -f "$WORK/units/chrony.service.enabled"; echo chrony >>"$WORK/dpkg-installed"; : >"$WORK/calls.log"
bash "$REPO/install.sh" >"$WORK/clock2.out" 2>&1 || { cat "$WORK/clock2.out"; fail "install with chrony installed but off failed"; }
grep -q 'apt-get install .*systemd-timesyncd\|^systemctl enable .*systemd-timesyncd' "$WORK/calls.log" && fail "systemd-timesyncd was installed although chrony is installed (the two exclude each other)"
grep -q "chrony is installed but not switched on" "$WORK/clock2.out" || fail "no hint that chrony is off"
sed -i '/^chrony$/d' "$WORK/dpkg-installed"
touch "$WORK/apt-fail"
bash "$REPO/install.sh" >"$WORK/clock3.out" 2>&1 || { cat "$WORK/clock3.out"; fail "a time service that cannot be installed broke the installation"; }
rm -f "$WORK/apt-fail"
grep -q "Could not install systemd-timesyncd" "$WORK/clock3.out" || fail "no warning that no time service could be installed"
bash "$REPO/install.sh" >"$WORK/clock4.out" 2>&1 || fail "the run that installs the time service failed"
[[ -e "$WORK/units/systemd-timesyncd.service.enabled" ]] || fail "systemd-timesyncd was not switched on when nothing else keeps the clock"

echo "--- uninstall"
# Things a running box has: runtime data, the first-start unit, the shortcut an earlier migration left, a start page of the user's own.
printf '%s\n' 0123456789abcdef0123456789abcdef >"$ROOT/var/lib/sinko/install-id"
echo '{"update": 1}' >"$ROOT/var/lib/sinko/handled.json"
touch "$ROOT/var/lib/sinko/firstboot" "$WORK/units/sinko-firstboot.service.enabled"
ln -s "$ROOT/opt/sinko/bin/sinko" "$ROOT/usr/local/bin/pihole-bahrain"
echo "    declining the question changes nothing"
echo n >"$WORK/answer"
env -u SINKO_NONINTERACTIVE SINKO_TTY="$WORK/answer" bash "$ROOT/opt/sinko/uninstall.sh" >"$WORK/un0.out" 2>&1 || fail "declined uninstall failed"
grep -q "Nothing changed" "$WORK/un0.out" || fail "no confirmation that nothing changed"
[[ -x "$ROOT/opt/sinko/bin/sinko" && -d "$ROOT/var/lib/sinko" ]] || fail "uninstall removed files although the answer was no"
: >"$WORK/calls.log"
[[ -f "$svc" ]] || fail "test setup: the announcement should be there before the uninstall"
bash "$ROOT/opt/sinko/uninstall.sh" >"$WORK/un.out" 2>&1 || { cat "$WORK/un.out"; fail "uninstall failed"; }
grep -q '^pihole -g' "$WORK/calls.log" || fail "uninstall did not refresh Pi-hole's block lists (through the gravity lock)"
[[ ! -e "$svc" ]] || fail "the announcement for the app was left behind: avahi would keep announcing a box without Sinko"
grep -q 'systemctl --no-block try-reload-or-restart avahi-daemon.service' "$WORK/calls.log" || fail "avahi was not asked to withdraw the announcement"
[[ -d "$ROOT/etc/avahi/services" ]] || fail "avahi's own folder was removed"
[[ ! -e "$ROOT/opt/sinko" && ! -e "$ROOT/var/www/html/pb" && ! -e "$ROOT/etc/sinko" ]] || fail "files left behind"
[[ ! -e "$ROOT/var/lib/sinko" ]] || fail "the runtime data folder (install-id, update results, first-start flag) was left behind"
[[ ! -e "$ROOT/etc/systemd/system/sinko-firstboot.service" && ! -e "$ROOT/etc/systemd/system/sinko.service" && ! -e "$ROOT/etc/systemd/system/sinko-lists.timer" ]] || fail "a unit file was left behind"
[[ ! -e "$ROOT/etc/systemd/system/sinko-remote.service" && ! -e "$WORK/units/sinko-remote.service.enabled" ]] || fail "the agent for reaching the box from away was left behind"
[[ ! -e "$WORK/units/sinko-firstboot.service.enabled" && ! -e "$WORK/units/sinko.service.enabled" ]] || fail "a unit was left enabled"
grep -q 'systemctl disable --now sinko.service sinko-lists.timer sinko-firstboot.service' "$WORK/calls.log" || fail "the first-start unit was not disabled"
[[ ! -e "$ROOT/usr/local/bin/pihole-bahrain" && ! -L "$ROOT/usr/local/bin/pihole-bahrain" ]] || fail "the old-command shortcut was left behind"
grep -q 'apt-get \(remove\|purge\)' "$WORK/calls.log" && fail "uninstall removed a package (avahi-daemon and unattended-upgrades stay)"
grep -qx 'avahi-daemon' "$WORK/dpkg-installed" || fail "avahi-daemon is gone"
[[ -f "$ua" ]] || fail "the security-update settings were removed: security updates would stop with Sinko"
grep -q mine "$ROOT/var/www/html/index.html" || fail "custom page not restored"
grep -q '"webserver.serve_all": "false"' "$WORK/ftl.json" || fail "serve_all not reverted"
grep -q 'kids.home' "$WORK/ftl.json" && fail "host entry not removed"
grep -q 'nas.lan' "$WORK/ftl.json" || fail "user host entry removed"
echo "    a link of somebody else's that has the old command's name stays"
ln -s /bin/true "$ROOT/usr/local/bin/pihole-bahrain"
mkdir -p "$ROOT/opt/sinko/bin"
printf '#!/bin/sh\nexit 0\n' >"$ROOT/opt/sinko/bin/sinko"; chmod +x "$ROOT/opt/sinko/bin/sinko"
bash "$REPO/uninstall.sh" >"$WORK/un2.out" 2>&1 || { cat "$WORK/un2.out"; fail "uninstall of a partial installation failed"; }
[[ -L "$ROOT/usr/local/bin/pihole-bahrain" ]] || fail "uninstall removed a link that is not ours"
[[ ! -e "$ROOT/opt/sinko" ]] || fail "the partial installation was not removed"

echo "--- uninstall when Sinko's objects cannot be taken out of Pi-hole: nothing is removed, the scheduler runs again, the message says what to do"
# A program whose "remove" fails, like one that cannot reach Pi-hole's API (the test setup shows what it looks like on a real box).
mkdir -p "$ROOT/opt/sinko/bin" "$ROOT/etc/sinko" "$ROOT/var/lib/sinko" "$ROOT/var/www/html/pb" "$ROOT/etc/systemd/system"
cat >"$ROOT/opt/sinko/bin/sinko" <<EOF
#!/bin/sh
echo "\$@" >>"$WORK/program.calls"
[ "\$1" = remove ] && { echo "sinko: Pi-hole does not answer" >&2; exit 1; }
exit 0
EOF
chmod +x "$ROOT/opt/sinko/bin/sinko"
echo '<meta name="generator" content="sinko">' >"$ROOT/var/www/html/index.html"
touch "$ROOT/etc/systemd/system/sinko.service" "$ROOT/var/lib/sinko/firstboot" "$WORK/units/sinko.service.enabled" "$WORK/units/sinko.service.active"
: >"$WORK/calls.log"; : >"$WORK/program.calls"
if bash "$REPO/uninstall.sh" >"$WORK/un3.out" 2>&1; then cat "$WORK/un3.out"; fail "uninstall went on although Sinko's objects are still in Pi-hole"; fi
grep -q "Sinko was NOT removed" "$WORK/un3.out" || { cat "$WORK/un3.out"; fail "no message that nothing was removed"; }
grep -q -- "--force" "$WORK/un3.out" || fail "the message does not say how to go on anyway"
grep -q "children's internet may stay off" "$WORK/un3.out" || fail "the message does not say that the children's internet may stay off"
[[ -x "$ROOT/opt/sinko/bin/sinko" && -d "$ROOT/var/www/html/pb" && -f "$ROOT/etc/systemd/system/sinko.service" && -d "$ROOT/etc/sinko" \
   && -f "$ROOT/var/lib/sinko/firstboot" ]] || fail "files were removed although Pi-hole still has Sinko's objects"
grep -q 'generator" content="sinko"' "$ROOT/var/www/html/index.html" || fail "the page was removed although Pi-hole still has Sinko's objects"
[[ -e "$WORK/units/sinko.service.enabled" && -e "$WORK/units/sinko.service.active" ]] || fail "the scheduler was left stopped or disabled after the failure"
grep -q 'systemctl disable' "$WORK/calls.log" && fail "a unit was disabled although nothing was removed"
grep -qx 'configure --remove-hostname --disable-web' "$WORK/program.calls" && fail "Pi-hole's settings were changed although the removal failed"
echo "    --force removes the files anyway, and says what is left in Pi-hole"
: >"$WORK/program.calls"
bash "$REPO/uninstall.sh" --force >"$WORK/un4.out" 2>&1 || { cat "$WORK/un4.out"; fail "uninstall --force failed"; }
grep -q "WARNING: Sinko's groups" "$WORK/un4.out" || fail "--force did not warn about what is left in Pi-hole"
[[ ! -e "$ROOT/opt/sinko" && ! -e "$ROOT/var/lib/sinko" && ! -e "$ROOT/var/www/html/pb" && ! -e "$ROOT/etc/systemd/system/sinko.service" ]] || fail "--force did not remove the files"
if bash "$REPO/uninstall.sh" --bogus >"$WORK/un5.out" 2>&1; then fail "an unknown option was accepted"; fi
grep -q "unknown option" "$WORK/un5.out" || fail "no message for an unknown option"
echo "--- the new scheduler has to prove that it works before the installation counts as finished"
fresh_start
echo kidsbox >"$ROOT/etc/hostname"
printf 'PRETTY_NAME="Armbian 25.8 trixie"\nID=debian\n' >"$WORK/os-release"
echo "    a scheduler that crashes again and again fails the installation, and is not switched on for the next start"
touch "$WORK/sched-crashloop"
if SINKO_SCHEDULER_WAIT=3 bash "$REPO/install.sh" >"$WORK/sched1.out" 2>&1; then cat "$WORK/sched1.out"; fail "an installation whose scheduler crashes again and again was reported as finished"; fi
grep -q "FAIL  the scheduler service keeps stopping and being restarted" "$WORK/sched1.out" || { cat "$WORK/sched1.out"; fail "the failed check is not shown"; }
grep -q "The new scheduler could not be proven to work" "$WORK/sched1.out" || fail "no explanation of what failed"
grep -q "journalctl -u sinko" "$WORK/sched1.out" || fail "no hint where to look"
grep -q "Sinko is ready" "$WORK/sched1.out" && fail "'Sinko is ready' was printed although the scheduler does not work"
[[ ! -e "$WORK/units/sinko.service.enabled" && ! -e "$WORK/units/sinko-lists.timer.enabled" ]] || fail "the scheduler was switched on for the next start before it had proved that it works"
rm -f "$WORK/sched-crashloop"
echo "    run again with a working scheduler, the installation finishes and switches it on"
bash "$REPO/install.sh" >"$WORK/sched2.out" 2>&1 || { cat "$WORK/sched2.out"; fail "the run after the problem was fixed failed"; }
grep -q "ok    the scheduler service has run for" "$WORK/sched2.out" || fail "the scheduler check is not in the output"
[[ -e "$WORK/units/sinko.service.enabled" && -e "$WORK/units/sinko-lists.timer.enabled" ]] || fail "the working scheduler was not switched on"
echo "    right after its start the scheduler reads as 'starting': the installer waits for it"
echo 1 >"$WORK/sched-starting"
bash "$REPO/install.sh" >"$WORK/sched3.out" 2>&1 || { cat "$WORK/sched3.out"; fail "a scheduler that was still starting failed the installation"; }
grep -q "ok    the scheduler service has run for" "$WORK/sched3.out" || fail "the installer did not wait until the scheduler had proved itself"
rm -f "$WORK/sched-starting"
echo "    ... but not for ever: one that is still 'starting' when the time is up fails it"
echo 99 >"$WORK/sched-starting"
if SINKO_SCHEDULER_WAIT=4 bash "$REPO/install.sh" >"$WORK/sched4.out" 2>&1; then cat "$WORK/sched4.out"; fail "a scheduler that never got past 'starting' was accepted"; fi
grep -q "FAIL  the scheduler service started" "$WORK/sched4.out" || { cat "$WORK/sched4.out"; fail "the reason is not shown"; }
rm -f "$WORK/sched-starting"
echo "    an update (the scheduler is switched on already) that makes it crash fails too, so that the updater puts the old version back"
touch "$WORK/sched-crashloop"
if SINKO_SCHEDULER_WAIT=3 bash "$REPO/install.sh" >"$WORK/sched5.out" 2>&1; then fail "an update whose scheduler crashes again and again was reported as finished"; fi
rm -f "$WORK/sched-crashloop"
echo "installer tests passed"
