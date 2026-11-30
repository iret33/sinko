# Changelog

All notable changes to Sinko. Versions follow [Semantic Versioning](https://semver.org); the newest release is at the top.
Boxes learn about a release from this repository's GitHub releases, whose notes are the section of this file.

## [3.4.2] - 2026-12-01

### Fixed
- **Pairing is much harder to block from a device at home.** The tries to pair were shared by every device at
  home, so a device (or a web page opened at home) that kept sending made-up pairings could hold the parent at "Too many
  tries" for as long as it went on. Tries are now counted for each address on the home network (5 a minute each); once 20
  have failed in a minute, only the addresses whose own tries failed in that minute have to wait. The box takes a
  pairing only when it comes the way the app sends it, which a web page cannot do. A device that keeps many connections open
  to the pairing port now gives way to a new connection instead of shutting it out, and a request with oversized headers is
  refused instead of taking megabytes of the box's memory. In our tests, pairing got through every time while a device with
  four addresses tried each of these ways to block it; a device that uses fifteen or more addresses at once can still shut
  pairing out for as long as it goes on. When Pi-hole on the box does not answer, pairing now says so, instead of answering
  as if the parent's session had ended.
- **A copy of a message sent from away is now refused after a power cut too.** 3.4.1 left a gap: the box has no clock battery,
  and after a power cut a message made shortly before it could be handed to the box once more by someone who kept a copy. The
  box now writes down the time of the latest message from away that it carried out (at most once a minute; the time only, not
  which phone sent it or what it asked) and refuses every message up to it after it starts again, however long the power was
  off, as long as the clock the box starts with is less than two hours behind. Left open: a message from the last minute
  before a restart that the box had not written down yet. If a power cut leaves the box's clock more than five minutes behind
  the last message it wrote down, reaching it from away waits until the box has set its clock from the internet, which it
  does as soon as it is online. In the rare case that the box's clock had run ahead while phones used it and is then put
  right, reaching it from away can wait up to two hours after its next restart.
- **From away, the app is told when Pi-hole on the box did not answer.** It said "The box needs a password before it can be
  reached from away", which was not the reason. The box's log (`sudo journalctl -u sinko-remote`, where `sudo sinko doctor`
  points) now says when Pi-hole stops answering the box and when it answers again.
- **An update from 3.4.0 no longer hides "Turn on for this phone" in the app for a few minutes.** While it was installed, the
  box could not ask 3.4.0's part for reaching it from away whether it could pair, and said it could not. It now keeps what it
  said, for up to ten minutes, until the new version has started.
- **One moment in which Pi-hole did not answer no longer counts as half an hour.** The box stops offering pairing when Pi-hole
  has not answered for half an hour. It counted from Pi-hole's last answer, which can be long before when nothing asked, so a
  single moment could take the offer away until the box's next check (up to five minutes). It now counts from the first
  question Pi-hole did not answer.
- **The box's connection to Sinko's relay follows the paired phones more reliably.** An unexpected error no longer stops the
  box from looking at the phones every 30 seconds (after it, forgetting every phone no longer closed the connection, and the
  page's Remove buttons were ignored until a restart). `sudo sinko remote --forget-all` at an unlucky moment no longer leaves
  the connection open for up to an hour, and a phone paired just as the last one was removed no longer makes the box skip its
  pause before it connects again.
- Smaller fixes for reaching the box from away: a slow answer from Pi-hole about its password is no longer trusted for longer
  than a quick one, and box.json keeps its `remote` only when it is exactly what the box writes.

## [3.4.1] - 2026-11-30

### Fixed
- **A message sent from away can no longer be played again after an update or a restart.** The box remembered which messages
  from away it had already carried out only until its part for reaching it from away restarted, which every update does.
  Someone who kept a copy of a message on its way could have handed it to the box once more in the minutes after that, for
  example the parent's "turn internet off" after the parent had already turned it back on. The box now refuses every message
  made before that part started; the app simply sends it again. A gap is left after a power cut: the box has no clock battery,
  so until it has set its clock from the internet, a message made in the minutes after the box last saved its clock could still
  be handed to it once more. With systemd-timesyncd from systemd 250 on, which saves the clock about every minute, those are
  about the last minute before the cut; on older systems, or with another time service, they can be much earlier.
- **"Turn on for this phone" works whichever connection the box uses: the cable, Wi-Fi or both.** The box answered pairing
  only on one of its connections, the one Pi-hole was set up on. A box moved from the cable to Wi-Fi (or back), or a box on the
  cable and Wi-Fi at once, could refuse every phone while the app offered to pair it, and the app said it could not reach the
  box. Pairing now answers on every connection of the box, still only for devices at home and only with the parent password.
  The app is offered pairing only while the box can pair a phone (Pi-hole not answering for a moment, while it restarts for
  example, does not take the offer away), and the phones already paired keep reaching the box from away whatever happens to
  pairing at home.
- **`sudo sinko remote --forget-all` works at once.** The box went on letting the forgotten phones in, and could even write them
  back, until it restarted. It now refuses them from their next message on and closes its connection to Sinko's relay within a
  minute, and the command says so.
- **Right after Pi-hole's password was removed, any phone at home could pair for a minute.** The box remembered for a minute
  that Pi-hole wanted a password. Pairing now asks Pi-hole each time whether a password is still wanted. For pairing, only a
  "no password" answer is remembered, for ten seconds, and during them pairing is refused.
- **Going back to a version from before 3.4.0 no longer leaves a part of the box failing every ten seconds.** After `sudo sinko
  rollback` or `sudo sinko update --ref v3.3.3 --force`, the part for reaching the box from away stayed switched on with nothing
  to start, and the box tried to start it again every ten seconds for as long as it ran. From this version on that part starts
  only when the installed version has it, and going back takes it away.
- The pairing port closes a connection whose request has not arrived in full within ten seconds, serves at most 16 at once and
  at most 4 from one address, and closes a connection from outside the home network at once; the box's own check whether it
  can pair is never shut out. One message from the relay that the box cannot read no longer ends its connection to the relay
  until the next restart. `sudo sinko doctor` says whether the part for reaching the box from away runs and can pair a phone,
  and at which address the app pairs.

## [3.4.0] - 2026-11-28

### Added
- **Reach the box from away.** The Sinko app for phones can now control the box when the phone is not at home (mobile data,
  work, a hotel). Pair a phone at home, signed in, in the app's *My box*; from then on its requests reach the box through
  Sinko's relay, encrypted end to end between that phone and the box, so the relay passes them on without being able to read
  or change them. Nothing leaves the home network until a phone is paired, and the box still asks for the parent password
  for everything. The page's *My box* lists the phones that can reach the box (*Reach from away*) and can remove one. What the
  relay sees and keeps is in the privacy statement. On your own box, `SINKO_REMOTE=0` when you install leaves it out.

## [3.3.3] - 2026-11-27

### Changed
- **The box no longer asks Pi-hole to clear its cache after a change of the rules.** 3.3.2 sent it a signal to clear what it
  remembers after every change (every Allow or Block, the big key, bedtime and breaks, and each address the box learned).
  Blocks never needed it: Pi-hole applies a change at once and decides a block before it looks at what it remembers.

*Correction:* these notes first said that the signal held up every device's lookups for a second or two on a small board.
The pauses measured on a box with 3.3.2 were in fact Pi-hole restarting, which the Sinko app for phones asked for after every
change made in it, as Sinko's page did up to 3.3.1. The app's next build no longer does it.

## [3.3.2] - 2026-11-27

### Fixed
- **The whole home's internet no longer drops for a moment when the rules change.** To make a change apply at once, the
  box restarted its address service (Pi-hole's DNS) after every change of the rules: every Allow or Block, **Turn internet
  off** and back on, the start and end of bedtime and of every break, and each time it learned a new address of a blocked
  app. Until the service was back, no device at home could open anything, the parents' included; on a small board with
  full block lists that took long enough to notice, and on some evenings it happened again and again. The box now clears
  what it remembers without stopping (the way `pihole reloaddns` does), so a change still applies at once and the internet
  stays on. A key pressed on the page right after another one no longer fails because the box was restarting.
- **The router can no longer be added as a child's device.** When the router asks the box for every device at home, it
  was the first device in **Add device**, and once added, bedtime and **Turn internet off** cut off everyone. *Add device*
  no longer offers the router or the box itself, and refuses their addresses typed by hand. A router added before this
  update is named on its row and at the top of the page: remove it under *Children's devices*. The setup list no longer
  counts the router's own use of the box as proof that the router sends the devices to it, and says what to change.
- **A busy home is no longer cut off by Pi-hole's own limit.** Pi-hole refuses every lookup from an address that asks more
  than 1000 times a minute, for the rest of that minute: a router that asks for every device meets it on a busy evening,
  and so does a child's device whose blocked app keeps trying. The box now allows 10000 a minute, unless you chose a limit
  of your own.

### Changed
- *Setup help* names the router setting to change: the one for the home network (often called LAN or DHCP), not the one
  for the internet (WAN).
- The troubleshooting guide has a section for a home that loses the internet now and then.

## [3.3.1] - 2026-10-27

### Fixed
- **What Sinko did for you showed no ads and no app tries on a real box.** Pi-hole notes which list stopped a lookup in a
  way of its own, and 3.3.0 read it wrong, so every stop by an ad list or an app's list was left out (Sinko's stand-in for
  Pi-hole in its tests made the same mistake, so no test saw it). After the update the box counts again, from Pi-hole's own
  history, the days 3.3.0 counted; the time the internet was off and the bedtime nights were right and stay.
- A day is closed only once Pi-hole has written all of it to its history (on some boxes that happens only once an hour),
  so the last minutes of a day are no longer missed.

## [3.3.0] - 2026-10-27

### Changed
- **A new look for the page, built around one button.** The page now looks like the control panel of a home appliance:
  a calm warm grey, flat panels, keys you can see are keys, and one orange key at the top: **Turn internet off**. It
  switches the internet off for the children's devices at once; the whole panel goes dark, and the key says **Turn it
  back on**. The panel always says, in one sentence, whether the children's internet is on or off and when it comes back:
  at the end of a break, when bedtime ends, or when you turn it back on. Light and dark, in English and Arabic.
- **Off for a while, from the same panel.** Beside the big key: **Off for 30 min**, **Off for 1 hour** and, in the
  evening and at night, **Off until** the morning (when your bedtime ends, or 7:00 without one); in the daytime that key
  is **Off for 2 hours**. **Another length** sets any other length. The *Offline break* quick mode is gone: these keys
  do the same. The quick modes left are *Homework* and *Free time*.
- **Apps: Allow or Block, in words.** Each app has two keys, **Allow** and **Block**, instead of a tile that changed
  colour. The blocked ones stand out down the list.
- **Bedtime in one sentence.** "Off at 21:00, back on at 6:30, Sunday to Thursday." The switch takes effect at once;
  the times and nights are under **Change times and nights**.
- **The live picture moved behind See it live.** The animated picture of what the box checks and stops now opens over
  the page, from **See it live** (in the new card and at the bottom of the page), so the page itself stays calm. The
  phone's Back button closes it.

### Added
- **What Sinko did for you.** A new card on the page, for *Today*, the *Last 7 days* and *Since* the box started counting:
  how much less you waited for ads, how much data that saved, how many ads and trackers the box stopped, how often each
  blocked app tried to open, how many nights bedtime was kept, how long the children's internet was off, and a chart of
  the ads stopped each day. **How we count** explains every number: about 50 ms of waiting and about 10 KB of data for
  each ad or tracker stopped (low estimates, the first one Brave's published figure). Type what 1 GB of data costs you
  and the card also says what the data saved was worth; that price stays on your phone.
- **The box keeps a small daily summary for this card.** Counts only (by app for the blocked apps): no websites,
  addresses or device names. It is kept on the box (and in its backups) for as long as Sinko is installed and never sent
  anywhere; sealing a ready-made box removes it. The box reads Pi-hole's own history every 15 minutes to count, and the
  page gets a copy about once an hour, after midnight and when an off period or bedtime ends. The privacy statement says
  exactly what it holds.

### Fixed
- After saving a bedtime, later changes made elsewhere (another phone, a timer that ended) now show in the bedtime
  fields again without reloading the page.

## [3.2.1] - 2026-10-26

### Added
- **Terms of use at first set-up.** After you choose the parent password (or the first time you sign in after this update),
  the page shows short terms of use, in English and Arabic, before it opens. **I agree, continue** accepts them. The full
  text is in [`docs/terms.md`](docs/terms.md), linked from that screen and from *My box*, *About*.

### Changed
- **Learning new addresses of blocked apps and the anonymous counter now start switched on.** Both are choices on the
  terms screen, already switched on; switch either off there before you agree, or at any time later in *My box*. The
  counter still sends nothing until you have answered, starts switched off on a box where you already said no to it, and
  is not offered at all on a box that has no counter address. The setup list no longer asks about the counter.
- The installer's counter question now suggests yes (`[Y/n]`).

## [3.2.0] - 2026-10-23

### Added
- **The Sinko app can find the box at home.** The box announces itself on the home network (Bonjour, the way printers
  do) with its name, its Sinko version and where its page is, so the coming Sinko app for phones can list it without
  being told an address. On your own box, `SINKO_MDNS=0` when you install switches it off, together with the `.local`
  name, and removing Sinko removes the announcement.
- The box's small information file (`/pb/box.json`, which any device at home can read) now also gives the box's name
  (the one that ends in `.local`), a random number the box makes for itself so that the app knows it again after the
  router gave it a new address, and the number of the contract between the box and the app. That number is not the
  counter's code and is never sent anywhere; a ready-made box makes its own when it is first started. On a box you set
  up yourself the name is the one you gave the computer, so if it says something about your family, devices at home can
  read it, as they already could through the `.local` name. The privacy statement says this.

### Fixed
- **Changing the password with two-factor sign-in on.** When the 6-digit code was wrong, or had just been used, *My box*
  said nothing and the button simply came back. It now says "Enter the password and the 6-digit code." and puts you in
  the code field.

### Known limits
- A box that has no password yet opens its welcome screen at `http://sinko.local/` and at its address. With Pi-hole's
  FTL 6.8 or newer, `http://family.lan/` shows the sign-in instead until a password is chosen, because Pi-hole then
  answers only for its own names.

## [3.1.0] - 2026-10-14

### Added
- **The box can learn new addresses of the apps you block** (optional, and off until you switch it on in *My box*). Apps
  keep adding new addresses, and the block lists cannot always keep up. When this is on, a small AI model on the box
  looks out for them: when a child's device has just been stopped from opening an app you blocked and then asks for a new
  address that belongs to that app, the box blocks that address too, for as long as the app is blocked. At most 20 new
  addresses of an app a day. *My box* lists what was learned, with **Allow again** for each, and a line under the apps
  says which apps learned something. What it learns stays on the box as rules and is not sent anywhere. On your own box,
  `sudo sinko learn` does the same from the command line.
- For maintainers: `tools/suggest-hosts.py` trains the same model on the block lists and lists the popular names it
  believes the lists miss, for a person to check on a device; a workflow runs it once a month. How it works and what it
  gets wrong: `docs/maintainers/host-model.md`.

## [3.0.4] - 2026-10-08

### Fixed
- **Blocked apps are blocked on more of what they use.** Instagram, YouTube, X, TikTok, Facebook, ChatGPT, Fortnite,
  PUBG and Discord now have the hosts their apps were seen to use that the lists missed (for example Instagram and
  YouTube video and sign-in servers). Every list was checked against a real Pi-hole with each service blocked on its own
  device: every listed host and every subdomain of it is blocked, and no service blocks another.
- Nine names that no longer resolve on public DNS were removed from the PlayStation, Xbox and Discord lists.

### Known limits
- A block stops new lookups. An app that already has a connection open keeps working until that connection drops.
- A device has to be added on the box before a block applies to it.
- Instagram images come from a host under the shared `fbcdn.net` domain. It is not blocked as a whole, because that would
  also block Facebook and Messenger images.

## [3.0.3] - 2026-10-07

### Changed
- **The live picture is now a circuit board.** Each device is a chip, the family box sits in the middle and the internet
  is a connector at the bottom. The wires now show what really happens: a device asks the box, and the answer always comes
  back from the box along the edge of the board, never straight from the internet. When the box needs to look an address
  up, it asks the internet on one wire and gets the reply on another. A blocked app falls into a black hole and goes
  nowhere. Small lights travel the wires: amber for a question, green for an answer, blue for an answer the box already
  knew, and red with ✕ for a no. The picture mirrors for Arabic and fits a phone screen.

### Added
- The project website has a step-by-step setup guide for parents: plugging in the box, powering it from the router's USB
  port, finding it, pointing the router to it and adding the children's devices.
- `tools/mirror/` sets up a copy of the releases on `updates.ioai.bh`. Boxes on this version still update from GitHub.

## [3.0.2] - 2026-10-07

### Fixed
- **My box no longer says an update failed when it did not.** After a rollback by hand (`sudo sinko rollback`) and then an
  update by hand (`sudo sinko update`) that worked, the page kept saying "the update did not finish, the previous version is
  back" for a week, although the newer version was running. An update by hand now tells the page that it worked, as an update
  from the page always did; and the page no longer shows "the previous version is back" when the version that failed is the
  one running.

## [3.0.1] - 2026-10-07

### Added
- **The anonymous "boxes online" counter is running** (`https://sinko-counter.sabdulla.workers.dev`). A box on this version asks the
  parent once, in *My box* and in the first-run checklist, whether it may be counted; until the parent says yes it sends
  nothing, and switching it off deletes the box's record at the counter. What is sent and when is unchanged from
  [`docs/privacy.md`](docs/privacy.md). The README badge and the project website show the count.

### Changed
- Every action in the project's GitHub workflows is pinned to a commit, and `lists/` has its own line in `CODEOWNERS`,
  so a change to the block lists that every box downloads is reviewed like code.

## [3.0.0] - 2026-10-06

Sinko 3.0 is the first public release: the project has a new name, a parent page that looks after the box by itself, and
everything needed to ship it on a ready-made Orange Pi Zero 3.

### Changed
- **New name: Sinko** (was pihole-bahrain, then "Family Internet"). The command is `sinko`, the code lives in
  `/opt/sinko`, settings in `/etc/sinko/config`, the services are `sinko.service` and `sinko-lists.*`, and the
  installer variables start with `SINKO_` instead of `PB_`. Pi-hole groups, lists and rules keep their internal `pb-`
  prefix, so nothing already set up is lost.
- Installing and updating now use a **checksum-verified release archive** from GitHub Releases instead of cloning the
  repository; `SINKO_REF=master` still installs a branch for developers. The checksum comes from the same place as the
  archive, so it protects against a damaged download, not against whoever controls the repository: `SECURITY.md` now says
  who is trusted when a box updates, and that releases are not signed yet.
- **The privacy statement says what leaves the box.** Pi-hole passes the names of sites it cannot answer itself to its
  upstream DNS service (Cloudflare for Families on a new Pi-hole that the installer sets up), which therefore sees site
  names and the home's internet address; the statement, the FAQ, the seller's guide and the website said otherwise. It
  also states the retention of Pi-hole's own history precisely (30 days only on a Pi-hole the installer sets up). It says
  how often the box asks GitHub (about two minutes after it starts, about daily, and again within the hour when GitHub could
  not be reached) and that an update also refreshes the block lists and fetches the one small file the doctor check uses.
- The install command is written in one form everywhere (`--proto '=https' --proto-redir '=https'`, also on the website);
  the README has its **Install** section again; the page, the README, the website and the social preview say one tagline
  per language ("Calm internet for the family" · «إنترنت هادئ للعائلة»).

### Added
- **My box** in the parent page: update (check, update now, automatic at night), box health, addresses, change the
  parent password, backup and restore, restart and shut down, the anonymous counter question, and About.
- **Updates from the page**, with checksum verification, a cached copy of the previous version, an automatic self-check
  and automatic rollback if the new version does not work. `sudo sinko update`, `sinko rollback`, `sinko selfcheck`.
  The page says "the previous version is back" only when it is; an update that stops halfway (a power cut) is judged by
  a self-check after about three minutes. `sudo sinko update --ref v3.0.1` **pins** the box to a version (the command says
  so, and `--ref latest` follows releases again). A request from the page is for now: the box ignores one that is more than
  15 minutes old by its own clock, which keeps the old "update" or "restart" inside a restored backup from firing.
- **First-run set-up** for ready-made boxes: a welcome screen to choose the parent password, and a short checklist
  (router, first device, counter question).
- The box **keeps its local name working** when the router gives it a new address, and is reachable as
  `<hostname>.local` (Avahi).
- An **optional, anonymous "boxes online" counter**, off until the parent says yes (see `docs/privacy.md`), a download
  count from GitHub Releases, and a project website. Switching the counter off **deletes the box's record** at the counter
  (the box asks it to forget its code; no shell is needed). The project's counter service is not running yet, so a 3.0.0
  box never asks the question and never sends anything; a later release switches it on.
- `tools/seal.sh` and `tools/firstboot.sh` to prepare and personalise the ready-made image (`docs/product-image.md`).
  A ready-made box has **no login**: help comes from the page, the router, the power cable or re-flashing (see the new
  "Ready-made box" section of `docs/troubleshooting.md`). Pi-hole on it is updated by re-flashing a newer image.
- Debian security updates are switched on by default (`SINKO_OS_UPDATES=0` to skip), and bedtime and timers wait for the
  clock to be set on boards without a real-time clock (for at most about ten minutes after the box starts, so a box that
  never reaches the network still follows its schedule).
- A scheduler that **cannot be crashed by an odd value** in the shared state (the page and the box normalise it identically, with
  one shared list of test cases), that gives its Pi-hole session back on every error, repairs a missing block list by itself
  (at most once an hour), and tells the page it is alive (`/pb/box.json`, which also carries the box's address and time zone so
  the router help can show a number, never a name). The page warns when that heartbeat stops.
- The installer **proves the new scheduler runs** before it retires the old one, installs every file by rename so a power cut
  cannot leave an empty one, and keeps your own Pi-hole rules (even an existing `^.*$` deny rule) untouched.
- Sealing a ready-made image also wipes the free space by default (`--no-zerofill` for test units), removes Wi-Fi profiles, the
  on-disk copy of the logs, Pi-hole's HTTPS key, application password and TOTP secret, and locks the root login last.
- An update needs **more than 200 MB free** and says plainly when it does not (nothing is changed, and the page says the
  previous version is back only after the box checked itself); a first installation needs more than 1 GB. A failed
  `sinko update --ref vX` leaves the choice of what the box follows as it was.
- A box whose **page and program were left of two versions** by a power cut during an update repairs itself from the copy it
  keeps (`sinko repair`, started by the scheduler after ten quiet minutes, at most once an hour); a failed night is tried
  again the same night when it was only the network or the disk.
- Every `pihole -g` that Sinko starts, and the nightly refresh, takes one lock, so two never rebuild Pi-hole's lists together.
- `sinko remove` no longer deletes a device that also holds a group of the owner's own in Pi-hole.
- **My box → About** shows the Pi-hole version; the page's scripts carry the release in their addresses, so a phone never
  runs a new page with old scripts after an update; the "boxes online" line is shown from two boxes up.
- The installer asks apt and dpkg in English whatever the system's language, asks the counter question only when a counter
  address exists, sets up `systemd-timesyncd` on a box with no time service, and uses `pihole setpassword` (the password
  briefly in that program's arguments, which the install guide says) for a Pi-hole that already has a password.
- The seal refuses a unit with another console login, without automatic security updates or a time service, or pinned to a
  version or a branch; its read-back of the SSH lock-down asks `sshd -G` (the host keys are gone by then); its zero-fill
  fails on anything but a full disk.
- GPL-3.0-or-later licence (lists: CC0), security policy, contribution guide, code of conduct, issue templates.

### Migrating from pihole-bahrain 2.x
Run `sudo pihole-bahrain update` (or the new install command). The installer moves your settings, keeps your devices,
rules and password, replaces the old services and leaves a `pihole-bahrain` command that points to `sinko`. The old updater
fetches the `master` branch, but a box that follows releases gets the checksum-verified release instead as soon as one is
published (and keeps a copy of it to go back to). A 2.x box
followed the `master` branch (the old default); after migrating it follows **releases**, like a new install.

## [2.2.0] - 2026-10-03
### Added
- **The live picture**: a card that draws, in plain words, what the family box is doing: devices on top, the box in the
  middle, the internet below, with the numbers checked and stopped in the last 24 hours, a guided tour and a detail
  sheet. Arabic is drawn right to left. It never changes a rule.
- The page follows the box's clock for timers and "last online".

## [2.1.0] - 2026-10-03
### Added
- `diagnose` and `watch` commands to find out why a blocked app still works; `use-mac` to re-register children added by IP.
- `doctor` checks that DNS really reaches the box for each child device.
- Troubleshooting and hardening advice in the README.
### Changed
- Device identities use the MAC address, never a rotating IPv6 address; the generated parent password never reaches the
  install log; IP or subnet client rows that override a child's rules are detected and reported.

## [2.0.1] - 2026-09-25
### Fixed
- Installer on an existing Pi-hole v6, stale host names, failed downloads.

## [2.0.0] - 2026-09-17
### Changed
- Rewritten as a standalone add-on for Pi-hole v6: one Pi-hole group and list per service, timers and bedtime enforced by a
  service on the box, parent page served at `/`.
