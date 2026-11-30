"""Reaching the box from away (`sinko remote`): the cryptography against the RFCs and against the app's own fixed-key vector
(fixtures/remote-noise-vector.json, a copy of the Sinko app's test/remote/noise-vector.json: the two sides must agree byte for
byte), the agent's refusals (damaged, unknown phone, stale or played twice, also after a restart), what it passes to Pi-hole and
what it brings back (paths, methods, headers, size), pairing at home (the session check, the session-free Pi-hole guard and
what it remembers, the limits, every interface, a device at home that says nothing or trickles a byte at a time, one address's
share of the places, the box's own places), box.json's `remote` (also while Pi-hole does not answer), the phones file changed
by another process (`sinko remote --forget-all`), and the relay connection over a WebSocket (hello, ping, frames, closing when
the last phone goes, messages it cannot read, its back-off)."""
import base64
import hashlib
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import logging
import math
import os
import select
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import mock_pihole  # noqa: E402

loader = importlib.machinery.SourceFileLoader("sinko_cli_remote", os.path.join(ROOT, "bin", "sinko"))
spec = importlib.util.spec_from_loader("sinko_cli_remote", loader)
pb = importlib.util.module_from_spec(spec)
loader.exec_module(pb)

with open(os.path.join(HERE, "fixtures", "remote-noise-vector.json")) as fh:
    VECTOR = json.load(fh)
h = bytes.fromhex


# ---------------------------------------------------------------- the phone's side, as the app's src/remote/noise.ts does it

class Phone:
    def __init__(self, secret=None):
        self.secret = secret or os.urandom(32)
        self.public = pb.x25519_public(self.secret)
        self.key_b64 = base64.b64encode(self.public).decode()

    def initiate(self, box_public, payload, ephemeral=None):
        """(message 1, finish(message 2) -> answer) like the app's initiate()."""
        s = pb._NoiseState()
        s.mix_hash(pb.REMOTE_PROLOGUE)
        s.mix_hash(box_public)
        e = ephemeral or os.urandom(32)
        e_pub = pb.x25519_public(e)
        s.mix_hash(e_pub)
        s.mix_key(pb.x25519(e, box_public))
        enc_static = s.encrypt_and_hash(self.public)
        s.mix_key(pb.x25519(self.secret, box_public))
        enc_payload = s.encrypt_and_hash(payload)

        def finish(reply):
            re_key = reply[:32]
            s.mix_hash(re_key)
            s.mix_key(pb.x25519(e, re_key))
            s.mix_key(pb.x25519(self.secret, re_key))
            return s.decrypt_and_hash(reply[32:])
        return e_pub + enc_static + enc_payload, finish

    def request(self, box_public, m="GET", p="/api/auth", headers=None, body=None, ts=None, ephemeral=None):
        req = {"v": 1, "ts": ts, "m": m, "p": p, "h": headers or {}}
        if body is not None:
            req["b"] = base64.b64encode(body).decode()
        return self.initiate(box_public, json.dumps(req).encode(), ephemeral)


def chacha_block_reference(key, nonce, counter):
    """RFC 8439 section 2.3, one block at a time, the plain way: what the lane-parallel version must equal."""
    M = 0xFFFFFFFF
    s = [0x61707865, 0x3320646E, 0x79622D32, 0x6B206574] + list(struct.unpack("<8I", key)) + [counter] + list(struct.unpack("<3I", nonce))
    x = list(s)
    rot = lambda v, n: ((v << n) | (v >> (32 - n))) & M        # noqa: E731

    def q(a, b, c, d):
        x[a] = (x[a] + x[b]) & M; x[d] = rot(x[d] ^ x[a], 16)  # noqa: E702
        x[c] = (x[c] + x[d]) & M; x[b] = rot(x[b] ^ x[c], 12)  # noqa: E702
        x[a] = (x[a] + x[b]) & M; x[d] = rot(x[d] ^ x[a], 8)   # noqa: E702
        x[c] = (x[c] + x[d]) & M; x[b] = rot(x[b] ^ x[c], 7)   # noqa: E702
    for _ in range(10):
        q(0, 4, 8, 12); q(1, 5, 9, 13); q(2, 6, 10, 14); q(3, 7, 11, 15)     # noqa: E702
        q(0, 5, 10, 15); q(1, 6, 11, 12); q(2, 7, 8, 13); q(3, 4, 9, 14)     # noqa: E702
    return struct.pack("<16I", *[(a + b) & M for a, b in zip(x, s)])


class Primitives(unittest.TestCase):
    def test_x25519_matches_rfc_7748(self):
        self.assertEqual(pb.x25519(h("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4"),
                                   h("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")).hex(),
                         "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552")
        alice = h("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
        bob = h("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
        self.assertEqual(pb.x25519_public(alice).hex(), "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")
        self.assertEqual(pb.x25519(alice, pb.x25519_public(bob)).hex(),
                         "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")

    def test_a_point_of_small_order_is_refused_as_the_app_refuses_it(self):
        with self.assertRaises(ValueError):
            pb.x25519(os.urandom(32), bytes(32))
        with self.assertRaises(ValueError):
            pb.x25519(os.urandom(32), (1).to_bytes(32, "little"))

    def test_poly1305_and_the_aead_match_rfc_8439(self):
        self.assertEqual(pb.poly1305(h("85d6be7857556d337f4452fe42d506a80103808afb0db2fd4abff6af4149f51b"),
                                     b"Cryptographic Forum Research Group").hex(), "a8061dc1305136c6c22b8baf0c0127a9")
        pt = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it."
        key, nonce, ad = bytes(range(0x80, 0xA0)), h("070000004041424344454647"), h("50515253c0c1c2c3c4c5c6c7")
        sealed = pb.aead_encrypt(key, nonce, ad, pt)
        self.assertEqual(sealed[:16].hex(), "d31a8d34648e60db7b86afbc53ef7ec2")
        self.assertEqual(sealed[-16:].hex(), "1ae10b594f09e26a7e902ecbd0600691")
        self.assertEqual(pb.aead_decrypt(key, nonce, ad, sealed), pt)
        for bad in (sealed[:-1] + bytes([sealed[-1] ^ 1]), bytes([sealed[0] ^ 1]) + sealed[1:], sealed[:10]):
            with self.assertRaises(ValueError):
                pb.aead_decrypt(key, nonce, ad, bad)
        with self.assertRaises(ValueError):
            pb.aead_decrypt(key, nonce, ad + b"x", sealed)

    def test_the_lanes_give_the_same_key_stream_as_one_block_at_a_time_across_every_boundary(self):
        key, nonce = os.urandom(32), os.urandom(12)
        n = pb._CHACHA_LANES + 3                    # past the first batch of lanes, so the second starts at the right counter
        data = os.urandom(64 * n - 21)
        ref = b"".join(chacha_block_reference(key, nonce, 7 + i) for i in range(n))[:len(data)]
        out = pb.chacha20_xor(key, nonce, 7, data)
        self.assertEqual(bytes(a ^ b for a, b in zip(out, data)), ref)
        self.assertEqual(pb.chacha20_xor(key, nonce, 7, b""), b"")
        for size in (1, 63, 64, 65, 200):
            self.assertEqual(pb.chacha20_xor(key, nonce, 1, bytes(size)), b"".join(chacha_block_reference(key, nonce, 1 + i) for i in range(4))[:size])

    def test_a_large_answer_is_sealed_in_seconds_not_minutes(self):
        # The board is about eight times slower than a laptop: the relay waits 25 s for an answer.
        data = os.urandom(2 * 1024 * 1024)
        t = time.monotonic()
        sealed = pb.aead_encrypt(os.urandom(32), bytes(12), b"", data)
        self.assertLess(time.monotonic() - t, 10, "about 0.3 s on a laptop; one byte at a time took minutes")
        self.assertEqual(len(sealed), len(data) + 16)


class NoiseVector(unittest.TestCase):
    """The app made these bytes with fixed keys (src/remote/noise.ts); the box must read and write the same ones."""

    def test_the_keys_of_the_vector(self):
        self.assertEqual(VECTOR["protocol"].encode(), pb.REMOTE_PROTOCOL)
        self.assertEqual(VECTOR["prologue"].encode(), pb.REMOTE_PROLOGUE)
        self.assertEqual(pb.x25519_public(h(VECTOR["boxSecret"])).hex(), VECTOR["boxPublic"])
        self.assertEqual(pb.x25519_public(h(VECTOR["phoneSecret"])).hex(), VECTOR["phonePublic"])

    def test_the_box_reads_message_1_and_writes_message_2_byte_for_byte(self):
        hs = pb.noise_respond(h(VECTOR["boxSecret"]), h(VECTOR["boxPublic"]), h(VECTOR["message1"]))
        self.assertEqual(hs.payload.decode(), VECTOR["request"])
        self.assertEqual(hs.phone_key.hex(), VECTOR["phonePublic"])
        self.assertEqual(hs.ephemeral, pb.x25519_public(h(VECTOR["phoneEphemeralSecret"])))
        self.assertEqual(hs.reply(VECTOR["answer"].encode(), h(VECTOR["boxEphemeralSecret"])).hex(), VECTOR["message2"])
        with self.assertRaises(ValueError):
            hs.reply(b"again")

    def test_the_phone_side_of_these_tests_makes_the_vector_too(self):
        phone = Phone(h(VECTOR["phoneSecret"]))
        msg1, finish = phone.initiate(h(VECTOR["boxPublic"]), VECTOR["request"].encode(), h(VECTOR["phoneEphemeralSecret"]))
        self.assertEqual(msg1.hex(), VECTOR["message1"])
        self.assertEqual(finish(h(VECTOR["message2"])).decode(), VECTOR["answer"])

    def test_a_changed_byte_anywhere_in_message_1_is_refused(self):
        m = bytearray(h(VECTOR["message1"]))
        for at in (40, 70, len(m) - 1):
            bad = bytearray(m)
            bad[at] ^= 0x01
            with self.assertRaises(ValueError):
                pb.noise_respond(h(VECTOR["boxSecret"]), h(VECTOR["boxPublic"]), bytes(bad))
        with self.assertRaises(ValueError):
            pb.noise_respond(os.urandom(32), h(VECTOR["boxPublic"]), bytes(m))     # made for another box
        with self.assertRaises(ValueError):
            pb.noise_respond(h(VECTOR["boxSecret"]), h(VECTOR["boxPublic"]), bytes(m[:95]))

    def test_the_route_is_a_hash_of_the_secret(self):
        secret = os.urandom(32)
        self.assertEqual(pb.remote_route(secret), hashlib.sha256(secret).hexdigest()[:32])


class Paths(unittest.TestCase):
    def test_only_the_api_and_the_pages_files_and_nothing_that_climbs_out(self):
        for ok in ("/api/auth", "/api/groups/pb-state", "/api/network/devices?max_devices=200&max_addresses=50", "/pb/box.json",
                   "/api/domains/deny/regex/%5E.%2A%24", "/api/stats/summary"):
            self.assertTrue(pb.remote_path_ok(ok), ok)
        for bad in ("/admin/", "/", "/api", "api/auth", "/api/../admin", "/pb/./x", "/api/%2e%2e/admin", "/api/%2E%2E/x",
                    "/api/a%2fb", "/api/a\\b", "/api/a b", "/api/a\nb", "/api/a#b", "//api/x", "/API/x", "/remote/v1/unpair",
                    "/api/%00", "/api/" + "a" * 2050, None, 5):
            self.assertFalse(pb.remote_path_ok(bad), bad)


# ---------------------------------------------------------------- Pi-hole stand-ins

class Recorder(http.server.ThreadingHTTPServer):
    """A Pi-hole that records what reached it and answers what the test says."""
    daemon_threads = True

    def __init__(self):
        self.seen = []
        self.answer = (200, {"Content-Type": "application/json", "Set-Cookie": "sid=x; HttpOnly", "X-Pi-hole": "yes",
                             "Content-Disposition": "attachment; filename=x.zip"}, b'{"ok":true}')
        self.auth_valid = False
        rec = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def handle_one(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                rec.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                if self.path == "/api/auth" and "sid" not in self.headers:
                    status, headers, data = 401, {"Content-Type": "application/json"}, b'{"session":{"valid":false}}'
                    if rec.auth_valid:
                        status, data = 200, b'{"session":{"valid":true}}'
                else:
                    status, headers, data = rec.answer
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_one

        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


def clear_tries(agent):
    """The pairing tries of the last minute forgotten, from every address."""
    agent.pair_tries.clear()
    agent.pair_tries_from.clear()


JSON = {"Content-Type": "application/json"}


class AgentCase(unittest.TestCase):
    NOW = 1795790000.0

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "remote")
        self.httpd, self.pihole = mock_pihole.serve(web_dir=os.path.join(ROOT, "web"))
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.now = self.NOW
        self.agent = pb.RemoteAgent(pb.RemoteStore(self.dir), base_url="http://127.0.0.1:%d" % self.httpd.server_port,
                                    relay_url=None, clock=lambda: self.now, password=mock_pihole.PASSWORD)
        state = tempfile.mkdtemp(dir=tmp.name)
        patch = unittest.mock.patch.dict(os.environ, {"SINKO_STATE_DIR": state})
        patch.start()
        self.addCleanup(patch.stop)
        self.state_dir = state
        self.sid = self.login()

    def login(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        conn.request("POST", "/api/auth", body=json.dumps({"password": mock_pihole.PASSWORD}), headers={"Content-Type": "application/json"})
        j = json.loads(conn.getresponse().read())
        conn.close()
        return j["session"]["sid"]

    def pair(self, phone=None, name="iPhone", sid=None):
        phone = phone or Phone()
        status, answer = self.agent.pair(self.sid if sid is None else sid, {"v": 1, "phoneKey": phone.key_b64, "name": name})
        return phone, status, answer

    def ask(self, phone, ts=None, **kw):
        msg1, finish = phone.request(self.agent.box_public, ts=self.now if ts is None else ts, **kw)
        frame = self.agent.handle_frame(pb.noise_frame(msg1))
        self.assertEqual(frame[0], pb.FRAME_NOISE, frame)
        return json.loads(finish(frame[1:])), msg1


class Pairing(AgentCase):
    def test_a_signed_in_parent_pairs_a_phone_and_gets_the_box_key_and_route(self):
        phone, status, answer = self.pair()
        self.assertEqual(status, 200)
        self.assertEqual(answer, {"v": 1, "boxKey": base64.b64encode(self.agent.box_public).decode(), "route": self.agent.route})
        self.assertRegex(answer["route"], r"^[0-9a-f]{32}\Z")
        phones = self.agent.store.phones()
        self.assertEqual([(p["key"], p["name"], p["added"], p["lastUsed"]) for p in phones], [(phone.key_b64, "iPhone", int(self.NOW), 0)])
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        for name in ("box.key", "route.secret", "phones.json"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, name)).st_mode), 0o600, name)
        with open(os.path.join(self.dir, "box.key"), "rb") as fh:
            self.assertEqual(pb.x25519_public(fh.read()), self.agent.box_public)

    def test_the_keys_survive_a_restart_and_the_same_phone_pairs_again_in_its_old_place(self):
        phone, _, first = self.pair()
        again = pb.RemoteAgent(pb.RemoteStore(self.dir), base_url=self.agent.base, relay_url=None, clock=lambda: self.now)
        self.assertEqual((again.box_public, again.route), (self.agent.box_public, self.agent.route))
        self.now += 50
        _, status, second = self.pair(phone, name="iPad")
        self.assertEqual((status, second), (200, first))
        self.assertEqual([(p["name"], p["added"]) for p in self.agent.store.phones()], [("iPad", int(self.NOW) + 50)])

    def test_no_session_or_a_wrong_one_is_refused_and_nothing_is_stored(self):
        for sid in ("", "nope", None, 12, "a\r\nb"):
            clear_tries(self.agent)
            _, status, answer = self.pair(sid=sid if sid is not None else "")
            self.assertEqual(status, 401, sid)
            self.assertEqual(answer["error"]["key"], "unauthorized")
        self.assertEqual(self.agent.store.phones(), [])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "phones.json")))

    def test_a_pihole_without_a_password_lets_nobody_pair(self):
        # With no password Pi-hole accepts any session id, and everything from away would reach it with none: the box must ask
        # for a password before it can be reached from away at all.
        self.pihole.pwhash = ""
        _, status, _ = self.pair()
        self.assertEqual(status, 401)
        self.assertEqual(self.agent.store.phones(), [])

    def test_pairing_asks_every_time_whether_pihole_still_wants_a_password(self):
        # A pairing a moment ago left "Pi-hole wants a password" in the agent's memory. Then the password is removed: from that
        # moment Pi-hole takes any session id, and a made-up one must not pair a phone (nor list or remove them).
        phone, status, _ = self.pair()
        self.assertEqual(status, 200)
        self.assertTrue(self.agent.guarded(), "the answer the agent keeps for requests from away")
        self.pihole.pwhash = ""
        clear_tries(self.agent)
        _, status, _ = self.pair(sid="made-up")
        self.assertEqual(status, 401)
        self.assertEqual(len(self.agent.store.phones()), 1)
        self.assertEqual(self.agent.phone_list("made-up")[0], 401)
        self.assertEqual(self.agent.unpair("made-up", {"v": 1, "phoneKey": phone.key_b64})[0], 401)
        self.assertEqual(len(self.agent.store.phones()), 1)

    def test_a_pihole_without_a_password_is_asked_once_for_a_run_of_requests_and_the_journal_told_once(self):
        # Pi-hole unclaimed, or 6.0 to 6.2 with localAPIauth off. 3.4.1's first cut asked it twice for every request with a
        # made-up session (any session is "valid" then, so whether it wants a password had to be asked too) and wrote a warning
        # each time. Refusing is the safe side: "it lets this machine in" is remembered for a moment, and the journal is told of
        # a change only.
        self.pihole.pwhash = ""
        calls = []
        real = self.agent.pihole

        def counting(method, path, *rest):
            calls.append(path)
            return real(method, path, *rest)
        self.agent.pihole = counting
        with self.assertLogs(pb.log, logging.INFO) as logs:
            for i in range(40):
                self.assertEqual(self.agent.phone_list("made-up-%d" % i)[0], 401)
                self.assertEqual(self.agent.unpair("made-up-%d" % i, {"v": 1, "id": "0" * 16})[0], 401)
        self.assertLessEqual(len(calls), 2, calls)
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])

    def test_a_password_chosen_is_seen_within_seconds_and_one_removed_at_once(self):
        clock = [5000.0]
        agent = pb.RemoteAgent(self.agent.store, base_url=self.agent.base, relay_url=None, clock=lambda: self.now,
                               password=mock_pihole.PASSWORD, monotonic=lambda: clock[0])
        chosen = self.pihole.pwhash
        self.pihole.pwhash = ""
        with self.assertLogs(pb.log, logging.INFO) as logs:
            self.assertEqual(agent.phone_list("made-up")[0], 401)
            self.pihole.pwhash = chosen                    # the parent chooses a password
            self.assertEqual(agent.phone_list(self.sid)[0], 401, "for a moment the box still refuses: the safe side")
            clock[0] += pb.REMOTE_GUARD_AGAIN
            self.assertEqual(agent.phone_list(self.sid)[0], 200, "then it asks again")
            self.assertEqual(agent.phone_list("made-up")[0], 401)
            self.pihole.pwhash = ""
            self.assertEqual(agent.phone_list("made-up")[0], 401, "a password removed is seen at once")
        self.assertEqual([r.levelname for r in logs.records], ["WARNING", "INFO", "WARNING"])

    def test_at_most_five_tries_a_minute_from_one_address_and_twenty_failed_from_all(self):
        def pair(who, sid=None):
            return self.agent.pair(self.sid if sid is None else sid, {"v": 1, "phoneKey": Phone().key_b64}, who)[0]
        for _ in range(5):
            self.assertEqual(pair("192.168.1.66", "wrong"), 401)
        self.assertEqual(pair("192.168.1.66"), 429, "the sixth try in a minute from one address is refused, even with a good session")
        # 3.4.0 counted every address together: a device sending made-up pairings (no Pi-hole call) kept the parent out.
        self.assertEqual(pair("192.168.1.20"), 200, "another address still pairs")
        for n in range(15):                                # 20 failed in all, from addresses that each stay within their five
            self.assertEqual(pair("192.168.1.%d" % (100 + n // 4), "wrong"), 401)
        self.assertEqual(pair("192.168.1.103", "wrong"), 429, "an address that failed is held back once twenty have failed")
        self.assertEqual(pair("192.168.1.103"), 429, "also with a good session")
        self.assertEqual(pair("192.168.1.30"), 200, "an address that has not failed (the parent's phone) is never held back")
        self.assertEqual(pair("192.168.1.20"), 200)
        self.agent.pair_tries = type(self.agent.pair_tries)((t - 61, w) for t, w in self.agent.pair_tries)
        for tries in self.agent.pair_tries_from.values():
            for i in range(len(tries)):
                tries[i] -= 61
        self.assertEqual(pair("192.168.1.66"), 200, "a minute later")
        self.assertEqual(list(self.agent.pair_tries_from), ["192.168.1.66"], "addresses with no try in the last minute are forgotten")

    def test_at_most_ten_phones(self):
        phones = []
        for i in range(10):
            clear_tries(self.agent)
            p, status, _ = self.pair(name="phone %d" % i)
            self.assertEqual(status, 200)
            phones.append(p)
        clear_tries(self.agent)
        _, status, answer = self.pair()
        self.assertEqual((status, answer["error"]["key"]), (409, "too_many_phones"))
        clear_tries(self.agent)
        self.assertEqual(self.pair(phones[3])[1], 200, "a phone that is paired already can pair again")
        self.assertEqual(len(self.agent.store.phones()), 10)

    def test_a_bad_key_or_body_is_refused(self):
        for body in (None, [], {"v": 2, "phoneKey": Phone().key_b64}, {"v": 1}, {"v": 1, "phoneKey": "not base64!"},
                     {"v": 1, "phoneKey": base64.b64encode(os.urandom(31)).decode()},
                     {"v": 1, "phoneKey": base64.b64encode(bytes(32)).decode()},            # a key of small order
                     {"v": 1, "phoneKey": Phone().key_b64, "name": 5}):
            clear_tries(self.agent)
            self.assertEqual(self.agent.pair(self.sid, body)[0], 400, body)
        self.assertEqual(self.agent.store.phones(), [])

    def test_the_name_is_cut_to_forty_characters_without_control_characters(self):
        self.pair(name="  Sara's\x00 phone\n" + "x" * 60)
        name = self.agent.store.phones()[0]["name"]
        self.assertEqual(len(name), 40)
        self.assertTrue(name.startswith("Sara's phone"))

    def test_the_list_has_no_keys_and_a_phone_is_removed_by_its_id_or_its_key(self):
        a, _, _ = self.pair(name="A")
        clear_tries(self.agent)
        b, _, _ = self.pair(name="B")
        status, answer = self.agent.phone_list(self.sid)
        self.assertEqual(status, 200)
        self.assertNotIn(a.key_b64, json.dumps(answer))
        self.assertEqual([p["name"] for p in answer["phones"]], ["A", "B"])
        self.assertEqual(sorted(answer["phones"][0]), ["added", "id", "lastUsed", "name"])
        self.assertEqual(self.agent.phone_list("wrong")[0], 401)
        self.assertEqual(self.agent.unpair("wrong", {"v": 1, "id": answer["phones"][0]["id"]})[0], 401)
        self.assertEqual(self.agent.unpair(self.sid, {"v": 1, "id": answer["phones"][0]["id"]}), (200, {"v": 1}))
        self.assertEqual([p["name"] for p in self.agent.store.phones()], ["B"])
        self.assertEqual(self.agent.unpair(self.sid, {"v": 1, "phoneKey": b.key_b64}), (200, {"v": 1}))
        self.assertEqual(self.agent.store.phones(), [])
        self.assertEqual(self.agent.unpair(self.sid, {"v": 1, "phoneKey": b.key_b64}), (200, {"v": 1}), "already gone is fine")
        self.assertEqual(self.agent.unpair(self.sid, {"v": 1})[0], 400)


class FromAway(AgentCase):
    def setUp(self):
        super().setUp()
        self.phone, status, _ = self.pair()
        self.assertEqual(status, 200)

    def test_a_paired_phone_reaches_pihole_with_its_session_and_gets_its_answer(self):
        answer, _ = self.ask(self.phone, p="/api/groups", headers={"sid": self.sid, "accept": "application/json"})
        self.assertEqual(answer["v"], 1)
        self.assertEqual(answer["s"], 200)
        self.assertIn("groups", json.loads(base64.b64decode(answer["b"])))
        self.assertLessEqual(set(answer["h"]), {"date", "content-type", "content-disposition"})
        self.assertIn("date", answer["h"])
        answer, _ = self.ask(self.phone, p="/api/groups")
        self.assertEqual(answer["s"], 401, "without the parent's session Pi-hole refuses, as at home")

    def test_a_body_goes_through_and_the_box_knows_when_the_phone_was_last_used(self):
        answer, _ = self.ask(self.phone, m="POST", p="/api/auth", headers={"content-type": "application/json"},
                             body=json.dumps({"password": mock_pihole.PASSWORD}).encode())
        self.assertEqual(answer["s"], 200)
        self.assertTrue(json.loads(base64.b64decode(answer["b"]))["session"]["valid"])
        self.assertEqual(self.agent.store.phones()[0]["lastUsed"], int(self.NOW))
        with open(os.path.join(self.dir, "phones.json")) as fh:
            self.assertEqual(json.load(fh)[0]["lastUsed"], int(self.NOW), "written to the card")
        mtime = os.stat(os.path.join(self.dir, "phones.json")).st_mtime_ns
        self.now += 3500
        self.ask(self.phone)
        self.assertEqual(os.stat(os.path.join(self.dir, "phones.json")).st_mtime_ns, mtime, "not written again within the hour")
        self.now += 101
        self.ask(self.phone)
        self.assertEqual(self.agent.store.phones()[0]["lastUsed"], int(self.NOW) + 3601)

    def test_an_unknown_phone_is_told_so_inside_message_2(self):
        answer, _ = self.ask(Phone())
        self.assertEqual(answer, {"v": 1, "e": "unknown"})

    def test_a_request_off_the_clock_or_played_again_is_stale_and_says_the_box_time(self):
        for ts in (self.NOW + 301, self.NOW - 301):
            answer, _ = self.ask(self.phone, ts=ts)
            self.assertEqual(answer, {"v": 1, "e": "stale", "now": int(self.NOW)})
        answer, _ = self.ask(self.phone, ts=self.NOW + 299)
        self.assertEqual(answer["s"], 401, "inside the window: on to Pi-hole (which wants a session)")
        self.assertEqual(len(self.agent.seen), 1)
        self.now += 601                         # an ephemeral key is forgotten after 600 s (its request is stale by then anyway)
        self.ask(self.phone)
        self.assertEqual(len(self.agent.seen), 1, "old ephemeral keys are forgotten")

    def test_a_replay_is_refused_inside_message_2(self):
        e = os.urandom(32)
        msg1, finish = self.phone.request(self.agent.box_public, ts=self.now, ephemeral=e)
        self.assertEqual(json.loads(finish(self.agent.handle_frame(pb.noise_frame(msg1))[1:]))["s"], 401)
        _, finish_again = self.phone.request(self.agent.box_public, ts=self.now, ephemeral=e)       # same bytes, fresh state
        self.assertEqual(json.loads(finish_again(self.agent.handle_frame(pb.noise_frame(msg1))[1:])),
                         {"v": 1, "e": "stale", "now": int(self.NOW)})

    def test_what_cannot_be_read_gets_a_clear_damaged(self):
        msg1, _ = self.phone.request(self.agent.box_public, ts=self.now)
        damaged = json.dumps({"e": "damaged"}, separators=(",", ":")).encode()
        for frame in (b"", b"\x02" + msg1, b"\x03" + msg1, b"\x01" + msg1[:-1] + bytes([msg1[-1] ^ 1]), b"\x01" + os.urandom(40)):
            self.assertEqual(self.agent.handle_frame(frame), b"\x02" + damaged)
        msg1, _ = self.phone.initiate(self.agent.box_public, b"not json")
        self.assertEqual(self.agent.handle_frame(pb.noise_frame(msg1)), b"\x02" + damaged)
        msg1, _ = self.phone.initiate(self.agent.box_public, json.dumps({"v": 1, "ts": self.now, "m": "GET", "p": "/api/x", "h": {"sid": 5}}).encode())
        self.assertEqual(self.agent.handle_frame(pb.noise_frame(msg1)), b"\x02" + damaged)

    def test_only_the_api_and_the_pages_files_with_five_methods(self):
        for m, p in (("GET", "/admin/"), ("GET", "/api/../admin/"), ("TRACE", "/api/auth"), ("OPTIONS", "/api/auth"),
                     ("GET", "/remote/v1/phones"), ("GET", "/remote/v1/unpair"), ("CONNECT", "/api/auth")):
            answer, _ = self.ask(self.phone, m=m, p=p, headers={"sid": self.sid})
            self.assertEqual(answer["s"], 404, (m, p))
            self.assertEqual(json.loads(base64.b64decode(answer["b"]))["error"]["key"], "not_found")
        answer, _ = self.ask(self.phone, p="/pb/box.json")
        self.assertEqual(answer["s"], 200)

    def test_a_pihole_that_needs_no_password_gets_nothing_from_away(self):
        self.pihole.pwhash = ""
        self.agent._guard = (0.0, False)
        answer, _ = self.ask(self.phone, p="/api/groups")
        self.assertEqual(answer["s"], 503)
        self.assertEqual(json.loads(base64.b64decode(answer["b"]))["error"]["key"], "remote_unsafe")

    def test_unpairing_from_away_removes_the_phone_that_asked_and_needs_the_session(self):
        clear_tries(self.agent)
        other, _, _ = self.pair(name="other")
        body = json.dumps({"v": 1, "phoneKey": other.key_b64}).encode()
        answer, _ = self.ask(self.phone, m="POST", p="/remote/v1/unpair", body=body)
        self.assertEqual(answer["s"], 401)
        self.assertEqual(len(self.agent.store.phones()), 2)
        answer, _ = self.ask(self.phone, m="POST", p="/remote/v1/unpair", headers={"sid": self.sid}, body=body)
        self.assertEqual(answer["s"], 200)
        self.assertEqual([p["name"] for p in self.agent.store.phones()], ["other"], "the phone that asked, never the key in the body")
        self.assertEqual(self.ask(self.phone)[0], {"v": 1, "e": "unknown"})

    def test_more_than_four_at_once_get_a_clear_busy(self):
        sent = []
        for _ in range(pb.REMOTE_AT_ONCE):
            self.agent.at_once.acquire()
        self.addCleanup(lambda: [self.agent.at_once.release() for _ in range(pb.REMOTE_AT_ONCE)])
        msg1, _ = self.phone.request(self.agent.box_public, ts=self.now)
        self.agent._on_frame(b"I" * 16, pb.noise_frame(msg1), sent.append)
        self.assertEqual(sent, [b"I" * 16 + b"\x02" + b'{"e":"busy"}'])


class AfterARestart(AgentCase):
    """The ephemeral keys the agent has seen live in its memory only. After a restart (every install and update restarts it, a
    reboot, a crash) a relay that kept a parent's message could hand it over once more, and a page write is a whole object: a
    grant played again would undo the cancel that came after it. A request made before the agent started is stale."""

    def setUp(self):
        super().setUp()
        self.phone, status, _ = self.pair()
        self.assertEqual(status, 200)
        self.rec = Recorder()
        self.addCleanup(self.rec.server_close)
        self.addCleanup(self.rec.shutdown)
        self.mono = 5000.0
        self.agent = self.new_agent()
        self.body = json.dumps({"name": "pb-offline", "comment": "", "enabled": True}).encode()

    def new_agent(self, **clocks):
        """sinko-remote (re)started on the same folder, with a Pi-hole that records what reaches it, on the test's clock. A test of
        a clock that is set also gives it the monotonic one (which only runs): `monotonic=lambda: self.mono`."""
        return pb.RemoteAgent(pb.RemoteStore(self.dir), base_url="http://127.0.0.1:%d" % self.rec.server_port, relay_url=None,
                              clock=lambda: self.now, **clocks)

    def puts(self):
        return [s for s in self.rec.seen if s[0] == "PUT"]

    def send(self, agent, msg1, e, ts):
        _, finish = self.phone.request(agent.box_public, m="PUT", p="/api/groups/pb-offline", headers={"sid": "S"}, body=self.body,
                                       ts=ts, ephemeral=e)      # the same bytes again, read with a fresh state of the phone's side
        return json.loads(finish(agent.handle_frame(pb.noise_frame(msg1))[1:]))

    def later(self, seconds):
        self.now += seconds
        self.mono += seconds

    def test_a_message_played_again_after_a_restart_is_stale_and_changes_nothing(self):
        e, made = os.urandom(32), self.now
        msg1, _ = self.phone.request(self.agent.box_public, m="PUT", p="/api/groups/pb-offline", headers={"sid": "S"},
                                     body=self.body, ts=made, ephemeral=e)
        self.assertEqual(self.send(self.agent, msg1, e, made)["s"], 200)
        self.assertEqual(len(self.puts()), 1)
        phones_file = os.path.join(self.dir, "phones.json")
        written = os.stat(phones_file).st_mtime_ns
        self.later(20)
        self.assertEqual(self.send(self.agent, msg1, e, made), {"v": 1, "e": "stale", "now": int(self.now)}, "same process")
        self.later(100)                                       # sinko-remote restarts (an update), still inside the five minutes
        again = self.new_agent()
        self.later(2)
        self.assertEqual(self.send(again, msg1, e, made), {"v": 1, "e": "stale", "now": int(self.now)})
        self.assertEqual(self.send(again, msg1, e, made)["e"], "stale")
        self.assertEqual(len(self.puts()), 1, "the request played again never reached Pi-hole")
        self.assertEqual(os.stat(phones_file).st_mtime_ns, written, "and nothing was written to the memory card")
        answer, _ = self.ask_with(again, ts=self.now)
        self.assertEqual(answer["s"], 200, "what the phone sends now goes through")

    def ask_with(self, agent, ts, **kw):
        kw.setdefault("p", "/api/groups")
        msg1, finish = self.phone.request(agent.box_public, ts=ts, **kw)
        frame = agent.handle_frame(pb.noise_frame(msg1))
        self.assertEqual(frame[0], pb.FRAME_NOISE, frame)
        return json.loads(finish(frame[1:])), msg1

    def test_the_start_moves_with_the_clock_when_the_box_sets_it(self):
        # A board without a battery-backed clock boots with an old time and steps forward once it reaches a time server: a start
        # noted on the old time would let every message of the minutes before the reboot be played again.
        e, made = os.urandom(32), self.now
        msg1, _ = self.phone.request(self.agent.box_public, m="PUT", p="/api/groups/pb-offline", headers={"sid": "S"},
                                     body=self.body, ts=made, ephemeral=e)
        self.assertEqual(self.send(self.agent, msg1, e, made)["s"], 200)
        self.now, self.mono = made - 86400, 7.0               # rebooted: the clock says yesterday, the monotonic clock starts anew
        again = self.new_agent(monotonic=lambda: self.mono)
        self.now, self.mono = made + 90, 37.0                 # 30 s later the time server answers: the agent started at made + 60
        self.assertEqual(again.started(), made + 60)
        self.assertEqual(self.send(again, msg1, e, made), {"v": 1, "e": "stale", "now": int(made) + 90})
        self.assertEqual(len(self.puts()), 1)
        self.assertEqual(self.ask_with(again, ts=self.now)[0]["s"], 200)

    def test_a_clock_put_back_after_the_start_does_not_lock_the_phones_out(self):
        self.now, self.mono = self.NOW + 3600, 10.0          # the clock was an hour ahead when the agent started
        again = self.new_agent(monotonic=lambda: self.mono)
        self.now, self.mono = self.NOW, 20.0                  # then it was put right
        self.assertEqual(self.ask_with(again, ts=self.now)[0]["s"], 200)

    def test_the_apps_one_retry_with_the_box_time_passes_even_in_the_first_second(self):
        # The app sends Math.round of its idea of the box's clock, and after "stale" tries once more with the `now` it was given.
        self.now, self.mono = self.NOW + 0.2, 50.0
        again = self.new_agent(monotonic=lambda: self.mono)
        self.now, self.mono = self.NOW + 0.4, 50.2
        first, _ = self.ask_with(again, ts=self.NOW)
        self.assertEqual(first, {"v": 1, "e": "stale", "now": int(self.NOW) + 1}, "never a `now` from before the start")
        second, _ = self.ask_with(again, ts=first["now"])
        self.assertEqual(second["s"], 200)


class ThePhonesFileChangedByAnotherProcess(AgentCase):
    """`sudo sinko remote --forget-all` is a process of its own, beside the agent that runs: the agent must not keep serving the
    phones it forgot, nor write them back when it next notes when a phone was used or pairs one."""

    def forget_all(self, wait=True):
        env = dict(os.environ, SINKO_REMOTE_DIR=self.dir, SINKO_API_URL="http://127.0.0.1:%d" % self.httpd.server_port)
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin", "sinko"), "remote", "--forget-all"], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if not wait:
            return proc
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        return out

    def on_disk(self):
        with open(os.path.join(self.dir, "phones.json")) as fh:
            return [p["name"] for p in json.load(fh)]

    def test_forgotten_phones_are_refused_at_once_and_never_written_back(self):
        lost, _, _ = self.pair(name="lost phone")
        self.assertEqual(self.ask(lost, p="/api/groups", headers={"sid": self.sid})[0]["s"], 200)
        said = self.forget_all()
        self.assertEqual(self.on_disk(), [])
        self.assertEqual(self.ask(lost, p="/api/groups", headers={"sid": self.sid})[0], {"v": 1, "e": "unknown"})
        self.now += 3600                                     # when the agent would note again when the phone was last used
        self.assertEqual(self.ask(lost, p="/api/groups", headers={"sid": self.sid})[0], {"v": 1, "e": "unknown"})
        self.assertEqual(self.on_disk(), [])
        clear_tries(self.agent)
        self.pair(name="new phone")
        self.assertEqual(self.on_disk(), ["new phone"], "a pairing does not bring the forgotten phone back")
        self.agent.mirror_once()
        group = next(g for g in self.pihole.groups if g["name"] == "pb-remote")
        self.assertEqual([p["name"] for p in json.loads(group["comment"])["phones"]], ["new phone"])
        self.assertIn("forgotten", said)

    def test_forget_all_waits_for_a_change_the_agent_is_making(self):
        self.pair(name="A")
        with self.agent.store.locked():
            proc = self.forget_all(wait=False)
            time.sleep(1.5)
            self.assertIsNone(proc.poll(), "it waits for the agent's lock on the phones")
            self.assertEqual(self.on_disk(), ["A"])
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(self.on_disk(), [])

    def test_the_relay_connection_closes_once_the_agent_sees_the_phones_are_gone(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        self.agent = pb.RemoteAgent(self.agent.store, base_url=self.agent.base, relay_url="ws://127.0.0.1:%d" % relay.port,
                                    clock=lambda: self.now, password=mock_pihole.PASSWORD)
        self.agent.link.backoff = (0.05, 0.2)
        self.addCleanup(self.agent.stop)
        self.agent.start()
        self.pair()
        self.assertTrue(relay.wait(lambda: len(relay.conns) == 1))
        self.forget_all()
        self.agent._mirror_wake.set()                       # its look at the page's copy, every 30 s while a phone is paired
        self.assertTrue(relay.wait(lambda: not relay.conns), "closed without waiting for a request from a forgotten phone")
        self.assertFalse(self.agent.link.wanted())


class WhatReachesPihole(AgentCase):
    def setUp(self):
        super().setUp()
        self.phone, _, _ = self.pair()
        self.rec = Recorder()
        self.addCleanup(self.rec.server_close)
        self.addCleanup(self.rec.shutdown)
        self.agent.base = "http://127.0.0.1:%d" % self.rec.server_port
        self.agent._guard = (time.monotonic(), True)

    def test_only_three_headers_go_in_and_three_come_back(self):
        answer, _ = self.ask(self.phone, m="PUT", p="/api/groups/x", body=b'{"a":1}',
                             headers={"sid": "S", "Content-Type": "application/json", "accept": "*/*", "cookie": "sid=steal",
                                      "host": "evil.example", "x-forwarded-for": "1.2.3.4", "authorization": "Basic x",
                                      "x-ftl-sid": "other"})
        method, path, headers, body = self.rec.seen[-1]
        self.assertEqual((method, path, body), ("PUT", "/api/groups/x", b'{"a":1}'))
        self.assertEqual(headers["sid"], "S")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["accept"], "*/*")
        self.assertEqual(headers["host"], "127.0.0.1:%d" % self.rec.server_port)
        for gone in ("cookie", "x-forwarded-for", "authorization", "x-ftl-sid"):
            self.assertNotIn(gone, headers)
        self.assertEqual(answer["h"].get("content-disposition"), "attachment; filename=x.zip")
        self.assertEqual(sorted(answer["h"]), ["content-disposition", "content-type", "date"], "never Set-Cookie")

    def test_an_answer_too_big_for_one_frame_is_a_502_and_one_that_fits_fits(self):
        limit = (pb.REMOTE_MAX_FRAME - 4096) // 4 * 3
        self.rec.answer = (200, {"Content-Type": "application/zip"}, os.urandom(limit + 1))
        answer, _ = self.ask(self.phone, p="/api/teleporter")
        self.assertEqual(answer["s"], 502)
        self.rec.answer = (200, {"Content-Type": "application/zip"}, os.urandom(limit))
        msg1, finish = self.phone.request(self.agent.box_public, p="/api/teleporter", ts=self.now)
        frame = self.agent.handle_frame(pb.noise_frame(msg1))
        self.assertLessEqual(len(frame), pb.REMOTE_MAX_FRAME, "the relay closes the box's connection for a bigger message")
        self.assertEqual(len(base64.b64decode(json.loads(finish(frame[1:]))["b"])), limit)

    def test_pihole_not_answering_is_a_502_inside(self):
        self.agent.base = "http://127.0.0.1:1"
        answer, _ = self.ask(self.phone)
        self.assertEqual(answer["s"], 502)


class PageCopy(AgentCase):
    """The page may talk only to Pi-hole (Pi-hole's content security policy), so the agent keeps the list of phones in the disabled
    group pb-remote, and the page asks for a removal by adding a phone's id to its `remove`."""

    def group(self):
        g = next((g for g in self.pihole.groups if g["name"] == "pb-remote"), None)
        return g, (json.loads(g["comment"]) if g else None)

    def set_comment(self, comment):
        g, _ = self.group()
        g["comment"] = comment

    def test_nothing_until_a_phone_is_paired_then_the_list_without_keys(self):
        self.assertFalse(self.agent.mirror_once())
        self.assertIsNone(self.group()[0], "no group on a box that never paired a phone")
        phone, _, _ = self.pair()
        self.assertTrue(self.agent.mirror_once())
        g, j = self.group()
        self.assertFalse(g["enabled"])
        self.assertEqual(j, {"v": 1, "phones": [{"id": pb.remote_phone_id(phone.key_b64), "name": "iPhone", "added": int(self.NOW),
                                                  "lastUsed": 0}], "remove": []})
        self.assertNotIn(phone.key_b64, g["comment"])
        self.assertFalse(self.agent.mirror_once(), "nothing new: not written again (each write reloads Pi-hole's lists)")

    def test_last_used_is_copied_at_most_a_day_late(self):
        phone, _, _ = self.pair()
        self.agent.mirror_once()
        self.ask(phone)
        self.assertTrue(self.agent.mirror_once(), "first use: written")
        self.now += 4000
        self.ask(phone)
        self.assertFalse(self.agent.mirror_once(), "an hour later: the page's 'x hours ago' may lag")
        self.now += 86400
        self.ask(phone)
        self.assertTrue(self.agent.mirror_once())
        self.assertEqual(self.group()[1]["phones"][0]["lastUsed"], int(self.now))

    def test_the_page_removes_a_phone_by_its_id(self):
        a, _, _ = self.pair(name="A")
        clear_tries(self.agent)
        b, _, _ = self.pair(name="B")
        self.agent.mirror_once()
        _, j = self.group()
        j["remove"] = [pb.remote_phone_id(a.key_b64), "0123456789abcdef", "not an id", 5]
        self.set_comment(json.dumps(j))
        self.assertTrue(self.agent.mirror_once())
        self.assertEqual([p["name"] for p in self.agent.store.phones()], ["B"])
        self.assertEqual([p["name"] for p in self.group()[1]["phones"]], ["B"])
        self.assertEqual(self.group()[1]["remove"], [])
        self.assertEqual(self.ask(a)[0], {"v": 1, "e": "unknown"})

    def test_phones_written_into_the_group_are_never_believed(self):
        phone, _, _ = self.pair()
        self.agent.mirror_once()
        stranger = Phone()
        _, j = self.group()
        j["phones"].append({"id": pb.remote_phone_id(stranger.key_b64), "name": "x", "added": 1, "lastUsed": 1, "key": stranger.key_b64})
        self.set_comment(json.dumps(j))
        self.assertTrue(self.agent.mirror_once(), "put right")
        self.assertEqual(len(self.group()[1]["phones"]), 1)
        self.assertEqual(self.ask(stranger)[0], {"v": 1, "e": "unknown"})

    def test_a_restored_backup_or_a_hand_edit_is_put_right(self):
        self.pair()
        self.agent.mirror_once()
        for comment in ("", "not json", '{"v":2}', '{"v":1,"phones":[{"id":"x"}]}', json.dumps({"v": 1, "phones": [], "remove": []})):
            self.set_comment(comment)
            self.assertTrue(self.agent.mirror_once(), comment)
            self.assertEqual(len(self.group()[1]["phones"]), 1)
        self.group()[0]["enabled"] = True
        self.assertTrue(self.agent.mirror_once())
        self.assertFalse(self.group()[0]["enabled"], "the group must never filter anything")

    def test_the_last_phone_removed_from_the_page_closes_the_relay_connection(self):
        self.agent.link = pb.RelayLink("ws://127.0.0.1:1/v1/box", self.agent.route_secret, self.agent._on_frame)
        self.addCleanup(self.agent.link.want, False)
        phone, _, _ = self.pair()
        self.assertTrue(self.agent.link.wanted())
        self.agent.mirror_once()
        _, j = self.group()
        j["remove"] = [j["phones"][0]["id"]]
        self.set_comment(json.dumps(j))
        self.agent.mirror_once()
        self.assertFalse(self.agent.link.wanted())
        self.assertEqual(self.group()[1]["phones"], [])

    def test_nothing_is_written_after_sinko_was_removed_on_purpose(self):
        self.pair()
        with open(os.path.join(self.state_dir, "removed"), "w") as fh:
            fh.write("1\n")
        self.assertFalse(self.agent.mirror_once())
        self.assertIsNone(self.group()[0])

    def test_the_mock_runs_the_real_agent_and_says_so_in_box_json(self):
        agent = mock_pihole.start_remote_agent(self.pihole, self.httpd.server_port, agent_port=0)
        self.addCleanup(agent.stop)
        self.assertEqual(self.pihole.box_info["remote"]["v"], 1)
        port = self.pihole.box_info["remote"]["port"]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/remote/v1/pair", body=json.dumps({"v": 1, "phoneKey": Phone().key_b64, "name": "mock"}),
                     headers={"sid": self.sid, **JSON})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        agent._mirror_wake.set()
        for _ in range(100):
            if self.group()[0]:
                break
            time.sleep(0.05)
        self.assertEqual([p["name"] for p in self.group()[1]["phones"]], ["mock"])


# ---------------------------------------------------------------- pairing over http, and the relay over a WebSocket

class HttpServer(AgentCase):
    def setUp(self):
        super().setUp()
        self.server = pb.RemoteServer(self.agent, ("127.0.0.1", 0))
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def call(self, method, path, body=None, headers=None):
        """As the app asks: a body goes as JSON, with its type."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=None if body is None else json.dumps(body),
                     headers={**(JSON if body is not None else {}), **(headers or {})})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, (json.loads(data) if data else None)

    def test_pair_list_and_unpair_over_http(self):
        phone = Phone()
        status, _, answer = self.call("POST", "/remote/v1/pair", {"v": 1, "phoneKey": phone.key_b64, "name": "iPhone"}, {"sid": self.sid})
        self.assertEqual((status, answer["route"]), (200, self.agent.route))
        status, _, answer = self.call("GET", "/remote/v1/phones", headers={"sid": self.sid})
        self.assertEqual([p["name"] for p in answer["phones"]], ["iPhone"])
        status, _, _ = self.call("POST", "/remote/v1/unpair", {"v": 1, "id": answer["phones"][0]["id"]}, {"sid": self.sid})
        self.assertEqual(status, 200)
        self.assertEqual(self.agent.store.phones(), [])
        self.assertEqual(self.call("POST", "/remote/v1/pair", {"v": 1, "phoneKey": phone.key_b64})[0], 401)
        self.assertEqual(self.call("GET", "/remote/v1/other")[0], 404)
        self.assertEqual(self.call("POST", "/api/auth", {})[0], 404, "the agent's port is not a way to Pi-hole")

    def test_no_other_site_may_read_the_answers(self):
        # Only the app asks here (it is native). The page reads pb-remote through Pi-hole instead: Pi-hole's own content security
        # policy (connect-src 'self') would stop it from asking another port anyway.
        status, headers, _ = self.call("GET", "/remote/v1/phones", headers={"Origin": "http://127.0.0.1", "sid": self.sid})
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("OPTIONS", "/remote/v1/phones", headers={"Origin": "http://127.0.0.1", "Access-Control-Request-Headers": "sid"})
        r = conn.getresponse()
        r.read()
        conn.close()
        self.assertEqual(r.status, 501, "no preflight is answered")
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))

    def test_a_big_body_is_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/remote/v1/pair", body=b"x" * 5000, headers={"sid": self.sid, **JSON})
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()

    def test_only_home_network_addresses(self):
        for ok in ("192.168.1.5", "10.0.0.2", "172.16.4.4", "127.0.0.1", "fe80::1", "fd00::5", "::ffff:192.168.1.5"):
            self.assertTrue(pb._remote_peer_ok(ok), ok)
        for bad in ("8.8.8.8", "2001:4860::8888", "::ffff:8.8.8.8", "0.0.0.0", "garbage", ""):
            self.assertFalse(pb._remote_peer_ok(bad), bad)

    def test_only_the_box_itself_may_ask_whether_the_agent_can_pair(self):
        # box.json and the doctor ask on 127.0.0.1; to anyone else the path does not exist.
        status, _, answer = self.call("GET", "/remote/v1/ready")
        self.assertEqual((status, answer), (200, {"v": 1, "pairing": True}))
        self.assertEqual(pb.remote_answers(self.port), "ready")
        self.pihole.outage_until = time.time() + 3600
        self.agent._guard = (0.0, False)
        self.assertEqual(self.call("GET", "/remote/v1/ready")[2], {"v": 1, "pairing": None}, "Pi-hole did not answer")
        self.assertEqual(pb.remote_answers(self.port), "unknown")
        self.pihole.outage_until = 0
        self.pihole.pwhash = ""
        self.agent._guard = (0.0, False)
        self.assertEqual(pb.remote_answers(self.port), "unsafe", "Pi-hole lets this machine in without a password")
        for box in ("127.0.0.1", "127.8.9.1", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(pb._remote_peer_is_box(box), box)
        for other in ("192.168.1.5", "10.0.0.2", "fe80::1", "0.0.0.0", "garbage", ""):
            self.assertFalse(pb._remote_peer_is_box(other), other)

    def test_what_does_not_answer_as_the_agent_is_silent(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        self.assertEqual(pb.remote_answers(free), "silent", "nothing listens")
        rec = Recorder()                                   # something else holds the port
        self.addCleanup(rec.server_close)
        self.addCleanup(rec.shutdown)
        self.assertEqual(pb.remote_answers(rec.server_port), "silent")
        for odd in (b'{"v":1}', b'{"v":1,"pairing":1}', b'{"v":1,"pairing":"yes"}', b'{"v":2,"pairing":true}', b'[1]'):
            rec.answer = (200, {"Content-Type": "application/json"}, odd)
            self.assertEqual(pb.remote_answers(rec.server_port), "silent", odd)

    def test_a_connection_that_says_nothing_is_closed_and_only_so_many_are_kept_at_once(self):
        # A device at home that opens connections and says nothing must not stop pairing, nor the agent's own calls to Pi-hole.
        self.assertEqual(self.server.RequestHandlerClass.timeout, pb.REMOTE_PAIR_TIMEOUT)
        server = Peers(self, self.agent, timeout=2.0, connections=2)
        idle = [server.connect("192.168.1.%d" % n) for n in (50, 51)]
        time.sleep(0.2)
        third = server.connect("192.168.1.52")
        self.assertEqual(closed_by_server(idle + [third], 1.0), [idle[0]], "over the limit: the one that waited longest makes way")
        started = time.monotonic()
        self.assertEqual(closed_by_server([idle[1], third], 5.0), [idle[1], third], "silent until the deadline: closed")
        self.assertLess(time.monotonic() - started, 4.0)
        self.assertEqual(server.call("192.168.1.52", "GET", "/remote/v1/phones", headers={"sid": self.sid}), 200,
                         "the places are free again")


def read_text(path):
    with open(path) as fh:
        return fh.read()


def server_busy(server):
    """For each place taken, 1 when its request has arrived."""
    with server._held_lock:
        return [1 if p[1] is None else 0 for p in server._places.values() if not p[2]]


def closed_by_server(socks, wait):
    """The connections (in the order given) that the server closed within `wait` seconds, sending nothing first."""
    shut, end = [], time.monotonic() + wait
    while len(shut) < len(socks) and time.monotonic() < end:
        ready, _, _ = select.select([s for s in socks if s not in shut], [], [], max(0.0, end - time.monotonic()))
        for s in ready:
            try:
                data = s.recv(1024)
            except OSError:
                data = b""
            assert data == b"", "the server answered instead of closing: %r" % data
            shut.append(s)
    return [s for s in socks if s in shut]


class Peers(pb.RemoteServer):
    """The pairing server, with each connection coming from the address the test names. Every connection here really comes
    from 127.0.0.1 (which is the box itself): the test says which device it stands for by the port it connects from, and the
    server's checks (who may connect, its places, the handler's home-network check) all see that address."""

    def __init__(self, case, agent, **limits):
        self.peers = {}
        super().__init__(agent, ("127.0.0.1", 0), **limits)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        case.addCleanup(self.server_close)
        case.addCleanup(self.shutdown)
        self.case = case

    def get_request(self):
        sock, (host, port) = super().get_request()
        return sock, (self.peers.get(port, host), port)

    def connect(self, peer):
        s = socket.socket()
        s.settimeout(10)
        s.bind(("127.0.0.1", 0))
        self.peers[s.getsockname()[1]] = peer
        s.connect(self.server_address)
        self.case.addCleanup(s.close)
        return s

    def call(self, peer, method, path, body=None, headers=None, conn=None):
        """The status of one request from `peer`; on `conn` (kept open) when given."""
        own = conn is None
        conn = conn or http.client.HTTPConnection(*self.server_address, timeout=10)
        try:
            if conn.sock is None:
                conn.sock = self.connect(peer)
            conn.request(method, path, body=None if body is None else json.dumps(body),
                         headers={**(JSON if body is not None else {}), **(headers or {})})
            r = conn.getresponse()
            r.read()
            return r.status
        finally:
            if own:
                conn.close()


class AHomeAddressCannotHoldPairing(AgentCase):
    """3.4.1's first cut timed out each read of a request, not the request, and counted every connection alike: a device at home
    that sent a byte every few seconds on 16 connections (or reconnected as soon as one was closed) shut out every pairing, and
    the box's own question for box.json, which then said `remote: null`. A request now has a deadline counted from when its
    connection was taken in; one address gets 4 of the home network's 16 places; the box itself is never counted; and an
    address outside the home network is closed before it takes one."""

    def setUp(self):
        super().setUp()
        self.server = Peers(self, self.agent)              # the real limits; only the address of each connection is made up
        self.port = self.server.server_address[1]

    def pair_from(self, peer, server=None):
        clear_tries(self.agent)                      # the five tries a minute are not under test here
        return (server or self.server).call(peer, "POST", "/remote/v1/pair", {"v": 1, "phoneKey": Phone().key_b64},
                                            {"sid": self.sid})

    def test_one_address_at_home_gets_four_connections_at_most_and_the_others_still_pair(self):
        held = [self.server.connect("192.168.1.66") for _ in range(6)]
        self.assertEqual(closed_by_server(held, 1.0), held[4:], "four kept, the fifth and sixth from the same address closed at once")
        self.assertEqual(self.pair_from("192.168.1.20"), 200, "another device pairs")
        self.assertEqual(pb.remote_answers(self.port), "ready", "and box.json's question is answered")

    def test_a_request_that_trickles_in_is_closed_at_its_deadline(self):
        server = Peers(self, self.agent, timeout=2.0)
        s = server.connect("192.168.1.66")
        stop = threading.Event()
        self.addCleanup(stop.set)

        def trickle():                                     # a byte every quarter second: no single read waits long
            for ch in b"GET /remote/v1/phones HTTP/1.1\r\n" * 8:
                if stop.wait(0.25):
                    return
                try:
                    s.send(bytes([ch]))
                except OSError:
                    return
        threading.Thread(target=trickle, daemon=True).start()
        started = time.monotonic()
        self.assertEqual(closed_by_server([s], 6.0), [s], "closed although bytes kept coming")
        self.assertLess(time.monotonic() - started, 3.5, "at the 2 s deadline, give or take")

    def test_a_connection_kept_open_gets_as_long_again_for_each_request(self):
        server = Peers(self, self.agent, timeout=2.0)
        conn = http.client.HTTPConnection(*server.server_address, timeout=10)
        self.addCleanup(conn.close)
        for _ in range(3):                                 # the third request comes 2.4 s after the connection was taken in
            self.assertEqual(server.call("192.168.1.20", "GET", "/remote/v1/phones", headers={"sid": self.sid}, conn=conn), 200)
            time.sleep(1.2)

    def test_the_box_itself_is_answered_while_the_home_network_holds_every_place(self):
        held = [self.server.connect("192.168.1.%d" % (50 + i // 4)) for i in range(16)]       # four addresses, four each
        self.assertEqual(closed_by_server(held, 1.0), [], "the home network's sixteen places")
        self.assertEqual(self.server.held(), {"192.168.1.%d" % (50 + i): 4 for i in range(4)})
        extra = self.server.connect("192.168.1.99")
        self.assertEqual(closed_by_server(held + [extra], 1.0), [held[0]], "a seventeenth takes the place of the one that waited longest")
        self.assertEqual(pb.remote_answers(self.port), "ready", "box.json's question is never counted")
        self.assertTrue(pb.remote_ready(state=lambda name: {"active": True, "age": 3600.0, "pid": 7, "restarts": 0},
                                        answers=lambda: pb.remote_answers(self.port)))

    def test_the_box_itself_is_never_counted_and_takes_none_of_the_home_networks_places(self):
        own = [self.server.connect("127.0.0.1") for _ in range(20)]       # the box's own programs: the deadline bounds each
        self.assertEqual(closed_by_server(own, 1.0), [])
        self.assertEqual(pb.remote_answers(self.port), "ready")
        self.assertEqual(self.pair_from("192.168.1.20"), 200)

    def test_kept_open_connections_from_four_addresses_with_a_cheap_request_now_and_then_do_not_shut_pairing_out(self):
        # 3.4.1: four addresses holding the sixteen places, each connection kept open with a request every few seconds (no
        # session: no Pi-hole call), let 0 of 20 pairings through. A new connection now takes the place of the one that has waited
        # longest for its next request; the device's own reconnects take places of its own connections back.
        server = Peers(self, self.agent, timeout=2.0)
        stop = threading.Event()
        self.addCleanup(stop.set)
        def hold(peer):
            while not stop.is_set():
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                try:
                    conn.sock = server.connect(peer)
                    while not stop.is_set():
                        conn.request("GET", "/remote/v1/phones")
                        conn.getresponse().read()
                        stop.wait(0.3)
                except (OSError, http.client.HTTPException):
                    pass                                   # closed for another: connect again at once
                finally:
                    conn.close()
        for i in range(16):
            threading.Thread(target=hold, args=("192.168.1.%d" % (50 + i // 4),), daemon=True).start()
        deadline = time.monotonic() + 5
        while sum(server.held().values()) < 16 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(sum(server.held().values()), 16, "the device holds every place")
        got = [self.pair_from("192.168.1.20", server) for _ in range(10)]
        self.assertEqual(got, [200] * 10, "every pairing gets through")
        self.assertEqual(pb.remote_answers(server.server_address[1]), "ready")

    def test_a_connection_whose_request_has_arrived_is_never_closed_for_another(self):
        release = threading.Event()
        self.addCleanup(release.set)
        real = self.agent.phone_list

        def slow(sid):                                     # Pi-hole is slow to answer: every request is in hand meanwhile
            release.wait(10)
            return real(sid)
        real_pair = self.agent.pair

        def slow_pair(*a):
            release.wait(10)
            return real_pair(*a)
        self.agent.phone_list, self.agent.pair = slow, slow_pair
        held = []
        body = json.dumps({"v": 1, "phoneKey": Phone().key_b64}).encode()
        for i in range(16):                                # half of them a list, half a pairing with its body
            s = self.server.connect("192.168.1.%d" % (50 + i // 4))
            if i % 2:
                s.sendall(b"POST /remote/v1/pair HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                          b"Content-Length: %d\r\n\r\n" % len(body) + body)
            else:
                s.sendall(b"GET /remote/v1/phones HTTP/1.1\r\nHost: x\r\n\r\n")
            held.append(s)
        deadline = time.monotonic() + 5
        while sum(server_busy(self.server)) < 16 and time.monotonic() < deadline:
            time.sleep(0.05)
        extra = self.server.connect("192.168.1.99")
        self.assertEqual(closed_by_server(held + [extra], 1.0), [extra], "no place waits for a request: the new one is closed")

    def test_a_device_with_four_addresses_holding_bodies_back_or_reconnecting_at_once_does_not_shut_pairing_out(self):
        # Found by the review of 3.4.2's first cut: four addresses whose connections send headers and hold the body back (then
        # connect again at the deadline), or connect again the moment they are closed, shut every pairing out while the
        # connection that waited longest was taken for a new one whatever its address.
        for style in ("body", "storm"):
            server = Peers(self, self.agent, timeout=2.0)
            stop = threading.Event()

            def hold(peer):
                while not stop.is_set():
                    try:
                        s = server.connect(peer)
                        if style == "body":
                            s.sendall(b"POST /remote/v1/pair HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                                      b"Content-Length: 50\r\n\r\n{")
                        s.recv(1024)                       # until it is closed
                        s.close()
                    except OSError:
                        pass
            for i in range(16):
                threading.Thread(target=hold, args=("192.168.1.%d" % (50 + i // 4),), daemon=True).start()
            deadline = time.monotonic() + 5
            while sum(server.held().values()) < 16 and time.monotonic() < deadline:
                time.sleep(0.05)
            got = []
            for _ in range(5):
                conn = http.client.HTTPConnection(*server.server_address, timeout=10)
                try:
                    conn.sock = server.connect("192.168.1.20")
                    time.sleep(0.05)                       # a phone on Wi-Fi: its request comes a moment after it connected
                    clear_tries(self.agent)
                    conn.request("POST", "/remote/v1/pair", body=json.dumps({"v": 1, "phoneKey": Phone().key_b64}),
                                 headers={"sid": self.sid, **JSON})
                    r = conn.getresponse()
                    r.read()
                    got.append(r.status)
                except (OSError, http.client.HTTPException) as err:
                    got.append(type(err).__name__)
                finally:
                    conn.close()
            stop.set()
            self.assertEqual(got, [200] * 5, style)
            for p in self.agent.store.phones():
                self.agent.remove_phone(p["key"], sync=False)

    def test_a_request_with_too_many_header_bytes_is_refused_and_its_place_given_back(self):
        # Python reads up to 100 header lines of 64 KiB: about 6 MiB of headers, tens of MiB of memory, for one request.
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        conn.sock = self.server.connect("192.168.1.66")
        conn.putrequest("GET", "/remote/v1/phones")
        for n in range(3):
            conn.putheader("X-Pad-%d" % n, "a" * 6000)
        conn.endheaders()
        r = conn.getresponse()
        r.read()
        conn.close()
        self.assertEqual(r.status, 431)
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        conn.sock = self.server.connect("192.168.1.66")
        conn.putrequest("GET", "/remote/v1/phones")
        conn.putheader("sid", self.sid)
        conn.putheader("X-Pad", "a" * 12000)            # under the limit, with the request line and the other headers
        conn.endheaders()
        r = conn.getresponse()
        r.read()
        conn.close()
        self.assertEqual(r.status, 200, "a request under the limit is answered")
        deadline = time.monotonic() + 3
        while self.server.held() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.server.held(), {})

    def test_the_place_is_given_back_when_no_thread_can_start_for_the_connection(self):
        real = threading.Thread.start
        def start(thread):
            if thread.name.startswith("Thread-") and "process_request_thread" in repr(getattr(thread, "_target", None)):
                raise RuntimeError("can't start new thread")
            return real(thread)
        with unittest.mock.patch.object(threading.Thread, "start", start), self.assertLogs(pb.log, logging.ERROR) as logs:
            s = self.server.connect("192.168.1.66")
            self.assertEqual(closed_by_server([s], 2.0), [s], "closed")
        self.assertIn("can't start new thread", logs.output[0])
        self.assertNotIn("192.168", "\n".join(logs.output), "no address in the journal")
        self.assertEqual(self.server.held(), {}, "and its place given back")
        self.assertEqual(self.pair_from("192.168.1.66"), 200)

    def test_a_failure_on_the_box_itself_reaches_the_journal_without_an_address(self):
        import errno
        def full(*a, **kw):
            raise OSError(errno.ENOSPC, "No space left on device")
        with unittest.mock.patch.object(pb, "atomic_write", full), self.assertLogs(pb.log, logging.ERROR) as logs:
            try:
                self.assertNotEqual(self.pair_from("192.168.1.66"), 200)
            except (OSError, http.client.HTTPException):
                pass                                       # no answer: the failure is in the journal
            deadline = time.monotonic() + 3
            while not logs.records and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertIn("No space left", "\n".join(logs.output))
        self.assertNotIn("192.168", "\n".join(logs.output))

    def test_an_answer_that_is_not_read_is_given_up_at_the_deadline_and_its_place_given_back(self):
        server = Peers(self, self.agent, timeout=1.5)
        s = server.connect("192.168.1.66")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stop = threading.Event()
        self.addCleanup(stop.set)
        def flood():                                       # requests pipelined, the answers never read
            s.settimeout(0.5)
            while not stop.is_set():
                try:
                    s.send(b"GET /x HTTP/1.1\r\nHost: x\r\n\r\n" * 64)
                except socket.timeout:
                    continue
                except OSError:
                    return
        threading.Thread(target=flood, daemon=True).start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not server.held():
            time.sleep(0.05)
        self.assertEqual(server.held(), {"192.168.1.66": 1})
        while time.monotonic() < deadline and server.held():
            time.sleep(0.1)
        self.assertEqual(server.held(), {}, "the write timed out: the connection was let go")

    def test_an_address_outside_the_home_network_is_closed_before_it_takes_a_place(self):
        strangers = [self.server.connect("8.8.8.8") for _ in range(20)]
        self.assertEqual(closed_by_server(strangers, 1.0), strangers, "closed at once, not when a request has arrived")
        self.assertEqual(self.pair_from("192.168.1.20"), 200)
        self.assertEqual(pb.remote_answers(self.port), "ready")


class BoxJsonSaysRemote(unittest.TestCase):
    """box.json's `remote` means the agent answers pairing on this box and can pair a phone now, not merely that its unit runs:
    on a box that refused every pairing, 3.4.0's box.json still offered it, and the app's "Turn on for this phone" failed."""

    def ready(self, said, info, program_age=None):
        said, clock, slept = list(said), [100.0], []

        def answers():
            return said.pop(0) if len(said) > 1 else said[0]

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += seconds
        got = pb.remote_ready(state=lambda name: info, answers=answers, sleep=sleep, mono=lambda: clock[0],
                              program_age=lambda: program_age)
        return got, slept

    def test_an_agent_that_answers_and_can_pair(self):
        self.assertEqual(self.ready(["ready"], None), (True, []))

    def test_an_agent_that_started_a_moment_ago_is_given_until_twenty_seconds_after_its_start(self):
        # Every install and update restarts it, and the installer writes box.json right after.
        up = {"active": True, "age": 3.0, "pid": 7, "restarts": 0}
        self.assertEqual(self.ready(["silent", "silent", "ready"], up), (True, [1, 1]))
        got, slept = self.ready(["silent"], up)
        self.assertFalse(got)
        self.assertEqual(sum(slept), pb.REMOTE_START_GRACE - 3)

    def test_an_agent_whose_pihole_did_not_answer_just_now_leaves_box_json_as_it_is(self):
        self.assertEqual(self.ready(["unknown"], None), (None, []))
        self.assertEqual(self.ready(["silent", "unknown"], {"active": True, "age": 3.0, "pid": 7, "restarts": 0}), (None, [1]))

    def test_not_for_an_agent_that_cannot_pair_or_has_run_for_a_while_or_keeps_restarting_or_does_not_run(self):
        for said, info in ((["unsafe"], {"active": True, "age": 900.0, "pid": 7, "restarts": 0}),
                           (["silent"], {"active": True, "age": 900.0, "pid": 7, "restarts": 0}),
                           (["silent"], {"active": True, "age": 1.0, "pid": 7, "restarts": 9}),
                           (["silent"], {"active": False, "age": None, "pid": 0, "restarts": 0}),
                           (["silent"], None)):
            self.assertEqual(self.ready(said, info), (False, []), (said, info))
            self.assertEqual(self.ready(said, info, program_age=3000.0), (False, []), (said, info))

    def test_an_agent_older_than_this_program_written_minutes_ago_is_the_one_before_an_update(self):
        # 3.4.0's agent cannot be asked on 127.0.0.1 (it was bound to one interface), and the installer writes box.json before it
        # restarts the agent: every update from 3.4.0 said `remote: null` for the minutes of the install.
        old = {"active": True, "age": 86400.0, "pid": 7, "restarts": 0}
        self.assertEqual(self.ready(["silent"], old, program_age=90.0), (None, []), "kept as it is")
        self.assertEqual(self.ready(["silent"], old, program_age=pb.REMOTE_INSTALL_WINDOW + 1), (False, []), "not for long")
        self.assertEqual(self.ready(["silent"], {"active": True, "age": 60.0, "pid": 7, "restarts": 0}, program_age=90.0),
                         (False, []), "an agent started after the program was written is this program's")
        self.assertEqual(self.ready(["unsafe"], old, program_age=90.0), (False, []), "an answer is an answer")
        self.assertEqual(self.ready(["silent"], {"active": False, "age": None, "pid": 0, "restarts": 0}, program_age=90.0),
                         (False, []))


class BoxJsonWhilePiholeDoesNotAnswer(AgentCase):
    """box.json's `remote` goes only on a definite answer. 3.4.1's first cut took "Pi-hole did not answer the agent" (FTL
    restarting, the nightly list refresh) for "Pi-hole lets anyone in": box.json said `remote: null` until its next write (up to
    five minutes), the page hid its list of phones and their Remove buttons, and app 1.1.0's "Turn off" at home forgot the
    pairing on the phone only. What box.json says keeps its shape: {"v":1,"port":8790}, or null."""

    UP = {"active": True, "age": 3600.0, "pid": 7, "restarts": 0}
    OFFERED = {"v": 1, "port": pb.REMOTE_PORT}

    def setUp(self):
        super().setUp()
        self.clock = [5000.0]
        self.agent = pb.RemoteAgent(self.agent.store, base_url=self.agent.base, relay_url=None, clock=lambda: self.now,
                                    password=mock_pihole.PASSWORD, monotonic=lambda: self.clock[0])
        server = pb.RemoteServer(self.agent, ("127.0.0.1", 0))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.root = tempfile.mkdtemp(dir=self.state_dir)
        os.mkdir(os.path.join(self.root, "pb"))
        real = pb.remote_answers
        for name, value in (("remote_answers", lambda: real(port)), ("unit_state", lambda name: self.UP)):
            patch = unittest.mock.patch.object(pb, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def remote(self):
        """box.json's `remote`, written now."""
        pb.write_box_info({}, ip=None, mdns=False, root=self.root, force=True)
        return pb.read_json_file(os.path.join(self.root, "pb", pb.BOX_INFO_FILE))["remote"]

    def pihole_down(self):
        self.pihole.outage_until = time.time() + 3600      # FTL restarting: every connection dropped, not even an error
        self.agent._guard = (0.0, False)                   # the agent's answer of a moment ago is forgotten (it keeps one a minute)

    def test_a_moment_when_pihole_does_not_answer_keeps_what_box_json_says(self):
        self.assertEqual(self.remote(), self.OFFERED)
        self.pihole_down()
        self.assertEqual(pb.remote_answers(), "unknown")
        self.assertEqual(self.remote(), self.OFFERED, "kept, exactly as it was")
        self.pihole.outage_until = 0
        self.assertEqual(pb.remote_answers(), "ready")
        self.assertEqual(self.remote(), self.OFFERED)

    def test_nor_does_it_offer_pairing_that_it_did_not_offer_before(self):
        self.pihole_down()
        self.assertIsNone(self.remote(), "the first box.json: nothing to keep")
        self.assertIsNone(self.remote(), "null stays null")
        path = os.path.join(self.root, "pb", pb.BOX_INFO_FILE)
        for odd in ({"v": 1, "port": 1234}, {"v": 2, "port": pb.REMOTE_PORT}, True, "yes"):
            with open(path, "w") as fh:
                json.dump({"v": 1, "remote": odd, "at": 1}, fh)
            self.assertIsNone(self.remote(), "only exactly what the box writes is kept: %r" % (odd,))

    def test_only_a_definite_answer_takes_it_away(self):
        self.assertEqual(self.remote(), self.OFFERED)
        self.pihole.pwhash = ""                            # Pi-hole lets anyone in
        self.agent._guard = (0.0, False)
        self.assertEqual(pb.remote_answers(), "unsafe")
        self.assertIsNone(self.remote())

    def test_pihole_not_answering_for_half_an_hour_counts_as_cannot_pair(self):
        self.assertEqual(self.remote(), self.OFFERED)
        self.pihole_down()
        self.assertEqual(self.remote(), self.OFFERED)
        self.clock[0] += pb.REMOTE_GUARD_UNKNOWN_MAX
        self.assertEqual(pb.remote_answers(), "unsafe", "a box whose Pi-hole never answers the agent cannot pair either")
        self.assertIsNone(self.remote())
        self.pihole.outage_until = 0
        self.assertEqual(self.remote(), self.OFFERED, "offered again as soon as Pi-hole answers")


class DefaultRouteInterface(unittest.TestCase):
    """The interface the doctor names: the one of the default route (the lowest metric when there are two), where box.json's
    address is. Pairing itself answers on every interface."""

    HEAD = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"

    def pick(self, routes):
        with tempfile.NamedTemporaryFile("w", suffix=".route", delete=False) as fh:
            fh.write(self.HEAD + "".join("%s\t%s\t0101A8C0\t%s\t0\t0\t%s\t00000000\t0\t0\t0\n" % r for r in routes))
        self.addCleanup(os.unlink, fh.name)
        with unittest.mock.patch.dict(os.environ, {"SINKO_ROUTE_FILE": fh.name}):
            return pb.default_route_interface()

    def test_the_way_to_the_router_with_the_lowest_metric(self):
        self.assertEqual(self.pick([("end0", "00000000", "0003", 100)]), "end0")
        self.assertEqual(self.pick([("end0", "00000000", "0003", 600), ("wlan0", "00000000", "0003", 100)]), "wlan0")
        self.assertEqual(self.pick([("end0", "00000000", "0003", 100), ("wlan0", "00000000", "0003", 600)]), "end0")

    def test_none_without_a_default_route_and_odd_lines_are_skipped(self):
        self.assertIsNone(self.pick([("end0", "0001A8C0", "0001", 100)]))
        self.assertIsNone(self.pick([]))
        self.assertEqual(self.pick([("end0", "00000000", "zz", 100), ("wlan0", "00000000", "0003", "x"),
                                    ("eth1", "00000000", "0003", 50)]), "eth1")


class PairingAtHome(AgentCase):
    """Pairing runs apart from the relay connection: whatever happens to it, phones paired before keep reaching the box from away.
    It answers on every interface (home network addresses only), so no choice of interface can leave it unreachable."""

    def run_pairing(self, address=("127.0.0.1", 0)):
        pairing = pb.RemotePairing(self.agent, address, every=0.05)
        thread = threading.Thread(target=pairing.run, daemon=True)
        thread.start()

        def stop():
            pairing.stop()
            thread.join(10)
            self.assertFalse(thread.is_alive(), "stop() ends it")
        self.addCleanup(stop)
        return pairing

    def wait_for(self, test, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            got = test()
            if got:
                return got
            time.sleep(0.02)
        self.fail("not within %s s" % timeout)

    def pair_at(self, port):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/remote/v1/pair", body=json.dumps({"v": 1, "phoneKey": Phone().key_b64}), headers={"sid": self.sid, **JSON})
        status = conn.getresponse().status
        conn.close()
        return status

    def test_the_agent_answers_pairing_on_every_interface(self):
        # 3.4.0 tied pairing to Pi-hole's dns.interface (SO_BINDTODEVICE): an interface that was out of date or gone, or a board
        # on the cable and Wi-Fi at once, refused every pairing while box.json offered it.
        made = []

        class Pairing:
            def __init__(self, agent, address, every=None):
                made.append(address)

            def run(self):
                pass

            def stop(self):
                pass

        class Agent:
            def __init__(self, store, relay_url=None):
                pass

            start = stop = lambda self: None
        os.environ.pop("SINKO_REMOTE_BIND", None)
        with unittest.mock.patch.object(pb, "RemotePairing", Pairing), unittest.mock.patch.object(pb, "RemoteAgent", Agent), \
                unittest.mock.patch.object(pb, "remote_relay_url", lambda: None), \
                unittest.mock.patch.object(pb.signal, "signal", lambda *a: None), \
                unittest.mock.patch.dict(os.environ, {"SINKO_REMOTE_DIR": self.dir}):
            self.assertEqual(pb.cmd_remote(unittest.mock.Mock(phones=False, forget_all=False)), 0)
        self.assertEqual(made, [("0.0.0.0", pb.REMOTE_PORT)])
        server = pb.RemoteServer(self.agent, ("0.0.0.0", 0))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(self.pair_at(server.server_address[1]), 200, "every interface: 127.0.0.1 too")

    def test_a_port_that_is_taken_is_tried_again(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        pairing = self.run_pairing(address=("127.0.0.1", port))
        time.sleep(0.3)
        self.assertIsNone(pairing.server)
        blocker.close()
        server = self.wait_for(lambda: pairing.server)
        self.assertEqual(self.pair_at(server.server_address[1]), 200)

    def test_paired_phones_reach_the_box_from_away_while_pairing_cannot_answer(self):
        # The agent as systemd runs it, in a process of its own, with the pairing port taken (or its interface gone, as when the
        # box moved from the cable to Wi-Fi): 3.4.0 stopped before it connected to the relay, and restarted every 10 s.
        phone, _, _ = self.pair()
        relay = FakeRelay()
        self.addCleanup(relay.close)
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        env = dict(os.environ, SINKO_REMOTE_DIR=self.dir, SINKO_API_URL="http://127.0.0.1:%d" % self.httpd.server_port,
                   SINKO_RELAY="ws://127.0.0.1:%d" % relay.port, SINKO_REMOTE_BIND="127.0.0.1:%d" % blocker.getsockname()[1])
        log_path = os.path.join(self.state_dir, "agent.log")
        with open(log_path, "w") as log_file:
            proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin", "sinko"), "remote"], env=env,
                                    stdout=subprocess.DEVNULL, stderr=log_file)

        def end():
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.addCleanup(end)

        def said():
            with open(log_path) as fh:
                return fh.read()
        connected = relay.wait(lambda: relay.conns or proc.poll() is not None, timeout=30)
        self.assertTrue(connected and proc.poll() is None, "the agent connected to the relay and kept running:\n" + said())
        msg1, finish = phone.request(self.agent.box_public, ts=time.time(), headers={"sid": self.sid}, p="/api/groups")
        rid = os.urandom(16)
        relay.send(rid + pb.noise_frame(msg1))
        self.assertTrue(relay.wait(lambda: rid in relay.answers, timeout=20))
        self.assertEqual(json.loads(finish(relay.answers[rid][1:]))["s"], 200)


class FakeRelay:
    """The relay's box side (the app's relay/server.mts): WebSocket, hello {route, secret} checked, {"ok":true}, pings, frames."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.hellos = []
        self.conns = []
        self.answers = {}
        self.cond = threading.Condition()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    @staticmethod
    def _frame(opcode, data):
        n = len(data)
        head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536
                                         else bytes([127]) + struct.pack(">Q", n))
        return head + data

    def _read(self, c, buf):
        while True:
            if len(buf) >= 2:
                n, at = buf[1] & 0x7F, 2
                if n == 126 and len(buf) >= 4:
                    n, at = struct.unpack(">H", bytes(buf[2:4]))[0], 4
                elif n == 127 and len(buf) >= 10:
                    n, at = struct.unpack(">Q", bytes(buf[2:10]))[0], 10
                if n < 126 or at > 2:
                    assert buf[1] & 0x80, "a client frame must be masked"
                    if len(buf) >= at + 4 + n:
                        mask = bytes(buf[at:at + 4])
                        data = bytes(b ^ mask[i % 4] for i, b in enumerate(buf[at + 4:at + 4 + n]))
                        op = buf[0] & 0x0F
                        del buf[:at + 4 + n]
                        return op, data
            chunk = c.recv(65536)
            if not chunk:
                raise ConnectionError
            buf += chunk

    def _serve(self, c):
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(4096)
        if not req.startswith(b"GET /v1/box HTTP/1.1\r\n"):          # the real relay drops any other upgrade
            c.close()
            return
        key = [ln.split(b":", 1)[1].strip() for ln in req.split(b"\r\n") if ln.lower().startswith(b"sec-websocket-key")][0]
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        buf = bytearray()
        try:
            op, data = self._read(c, buf)
            hello = json.loads(data)
            ok = op == 1 and hashlib.sha256(bytes.fromhex(hello["secret"])).hexdigest()[:32] == hello["route"]
            with self.cond:
                self.hellos.append(hello)
                if not ok:
                    c.sendall(self._frame(8, struct.pack(">H", 4003)))
                    return
                self.conns.append(c)
                self.cond.notify_all()
            c.sendall(self._frame(1, b'{"ok":true}'))
            c.sendall(self._frame(9, b"ping"))
            while True:
                op, data = self._read(c, buf)
                with self.cond:
                    if op == 10:
                        self.answers["pong"] = data
                    elif op == 2:
                        self.answers[data[:16]] = data[16:]
                    elif op == 8:
                        self.answers["closed"] = True
                        return
                    self.cond.notify_all()
        except (ConnectionError, OSError, ValueError, AssertionError):
            pass
        finally:
            with self.cond:
                if c in self.conns:
                    self.conns.remove(c)
                self.cond.notify_all()
            c.close()

    def send(self, data):
        with self.cond:
            self.conns[-1].sendall(self._frame(2, data))

    def send_text(self, text):
        with self.cond:
            self.conns[-1].sendall(self._frame(1, text.encode()))

    def wait(self, test, timeout=10):
        with self.cond:
            return self.cond.wait_for(test, timeout)

    def close(self):
        self.sock.close()
        with self.cond:
            for c in self.conns:
                try:
                    c.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class RelayConnection(AgentCase):
    def setUp(self):
        super().setUp()
        self.relay = FakeRelay()
        self.addCleanup(self.relay.close)
        self.agent = pb.RemoteAgent(self.agent.store, base_url=self.agent.base, relay_url="ws://127.0.0.1:%d" % self.relay.port)
        self.assertEqual(self.agent.link.url, "ws://127.0.0.1:%d/v1/box" % self.relay.port, "the relay's box side")
        self.agent.link.backoff = (0.05, 0.2)
        self.addCleanup(self.agent.link.want, False)

    def test_no_connection_until_a_phone_is_paired_and_none_after_the_last_is_removed(self):
        self.agent.start()
        time.sleep(0.3)
        self.assertEqual(self.relay.hellos, [], "nothing leaves the home network before a phone is paired")
        phone, status, answer = self.pair()
        self.assertEqual(status, 200)
        self.assertTrue(self.agent.link.connected.is_set(), "pairing answers once the relay took the route")
        self.assertEqual(self.relay.hellos[0], {"route": answer["route"], "secret": self.agent.route_secret.hex()})
        self.assertTrue(self.relay.wait(lambda: self.relay.answers.get("pong") == b"ping"), "a ping gets its pong")

        msg1, finish = phone.request(self.agent.box_public, ts=time.time(), headers={"sid": self.sid}, p="/api/groups")
        rid = os.urandom(16)
        self.relay.send(rid + pb.noise_frame(msg1))
        self.assertTrue(self.relay.wait(lambda: rid in self.relay.answers))
        self.assertEqual(json.loads(finish(self.relay.answers[rid][1:]))["s"], 200)

        self.relay.send(b"short")                                       # no id: ignored
        rid2 = os.urandom(16)
        self.relay.send(rid2 + b"\x01garbage")
        self.assertTrue(self.relay.wait(lambda: rid2 in self.relay.answers))
        self.assertEqual(self.relay.answers[rid2], b'\x02{"e":"damaged"}')

        self.assertEqual(self.agent.unpair(self.sid, {"v": 1, "phoneKey": phone.key_b64}), (200, {"v": 1}))
        self.assertTrue(self.relay.wait(lambda: not self.relay.conns), "the last phone gone closes the connection")
        self.assertFalse(self.agent.link.wanted())

    def test_a_phone_that_unpairs_from_away_gets_its_answer_before_the_connection_closes(self):
        phone, _, _ = self.pair()
        msg1, finish = phone.request(self.agent.box_public, m="POST", p="/remote/v1/unpair", headers={"sid": self.sid},
                                     body=b'{"v":1}', ts=time.time())
        rid = os.urandom(16)
        self.relay.send(rid + pb.noise_frame(msg1))
        self.assertTrue(self.relay.wait(lambda: rid in self.relay.answers), "the answer came before the close")
        self.assertEqual(json.loads(finish(self.relay.answers[rid][1:]))["s"], 200)
        self.assertTrue(self.relay.wait(lambda: not self.relay.conns), "then the last phone gone closes the connection")
        self.assertEqual(self.agent.store.phones(), [])

    def test_it_comes_back_after_the_relay_drops_it(self):
        self.pair()
        self.assertTrue(self.relay.wait(lambda: len(self.relay.conns) == 1))
        with self.relay.cond:
            self.relay.conns[0].shutdown(socket.SHUT_RDWR)
        self.assertTrue(self.relay.wait(lambda: len(self.relay.hellos) >= 2), "reconnected with back-off")
        self.assertTrue(self.relay.wait(lambda: len(self.relay.conns) == 1))

    def test_a_text_message_from_the_relay_that_cannot_be_read_does_not_end_the_connection(self):
        phone, _, _ = self.pair()
        self.assertTrue(self.relay.wait(lambda: len(self.relay.conns) == 1))
        self.relay.send_text("[" * 500000)          # nested deeper than any JSON reader goes: RecursionError, not ValueError
        self.relay.send_text("not json")
        msg1, finish = phone.request(self.agent.box_public, ts=time.time(), headers={"sid": self.sid}, p="/api/groups")
        rid = os.urandom(16)
        self.relay.send(rid + pb.noise_frame(msg1))
        self.assertTrue(self.relay.wait(lambda: rid in self.relay.answers), "the link still hands frames to the agent")
        self.assertEqual(json.loads(finish(self.relay.answers[rid][1:]))["s"], 200)

    def test_an_unexpected_error_while_a_frame_is_handed_over_reconnects_instead_of_ending_the_link(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        calls = []

        def on_frame(fid, frame, send):
            calls.append(fid)
            if len(calls) == 1:
                raise RuntimeError("can't start new thread")
            send(fid + b"\x02{}")
        link = pb.RelayLink("ws://127.0.0.1:%d/v1/box" % relay.port, os.urandom(32), on_frame, backoff=(0.05, 0.2))
        link.want(True)
        self.addCleanup(link.want, False)
        # Frames count only after the relay's {"ok":true} (`connected`): one sent before it would be dropped, not fail.
        self.assertTrue(link.connected.wait(10))
        relay.send(b"A" * 16 + b"x")
        self.assertTrue(relay.wait(lambda: len(relay.hellos) >= 2), "connected again after back-off")
        self.assertTrue(link.connected.wait(10), "and the relay said ok on the new connection")
        relay.send(b"B" * 16 + b"y")
        self.assertTrue(relay.wait(lambda: b"B" * 16 in relay.answers))

    def test_an_unreachable_relay_is_tried_less_and_less_often_while_the_agent_keeps_wanting_it(self):
        # The agent says what it wants at every look at pb-remote (every 30 s while a phone is paired). In 3.4.1's first cut each
        # time woke the connection from its back-off: every box tried an unreachable relay every 30 s instead of every 5 minutes.
        refuser = socket.socket()
        refuser.bind(("127.0.0.1", 0))
        refuser.listen(16)
        self.addCleanup(refuser.close)
        tries = []

        def refuse():                                      # takes the connection and drops it: no WebSocket here
            while True:
                try:
                    c, _ = refuser.accept()
                except OSError:
                    return
                tries.append(time.monotonic())
                c.close()
        threading.Thread(target=refuse, daemon=True).start()
        self.pair()
        self.agent.link.want(False)
        agent = pb.RemoteAgent(self.agent.store, base_url=self.agent.base, password=mock_pihole.PASSWORD,
                               relay_url="ws://127.0.0.1:%d" % refuser.getsockname()[1])
        agent.link.backoff = (0.5, 30)                     # tries at 0 s, then after 0.25-0.75 s, 0.5-1.5 s, 1-3 s, ...
        with unittest.mock.patch.object(pb, "REMOTE_MIRROR_EVERY", 0.05):
            agent.start()
            try:
                time.sleep(2.5)
            finally:
                agent.stop()
        self.assertGreaterEqual(len(tries), 2, "it does try again")
        self.assertLessEqual(len(tries), 5, "about four tries in 2.5 s, not one at every look (every 0.05 s here): %d" % len(tries))

    def test_after_the_relay_drops_it_the_box_waits_its_back_off_before_calling_again(self):
        # A wake left over from the agent's look made every box call the relay again at the very moment it dropped them all.
        link = pb.RelayLink("ws://127.0.0.1:%d/v1/box" % self.relay.port, os.urandom(32), lambda *a: None, backoff=(1.0, 30))
        link.want(True)
        self.addCleanup(link.want, False)
        self.assertTrue(link.connected.wait(10))
        for _ in range(3):
            link.want(True)                                # the agent's look, while the connection is up
        n = len(self.relay.hellos)
        with self.relay.cond:
            self.relay.conns[0].shutdown(socket.SHUT_RDWR)
        dropped = time.monotonic()
        self.assertTrue(self.relay.wait(lambda: len(self.relay.hellos) > n, 10), "it calls again")
        self.assertGreater(time.monotonic() - dropped, 0.4, "after its back-off (1 s with jitter: 0.5 to 1.5 s), not at once")

    def test_a_relay_address_that_is_not_wss_is_refused(self):
        self.assertEqual(pb.remote_relay_url({}), "wss://relay.sayedho.me")
        self.assertEqual(pb.remote_relay_url({"SINKO_RELAY": "wss://relay.example/"}), "wss://relay.example")
        self.assertEqual(pb.remote_relay_url({"SINKO_RELAY": "ws://127.0.0.1:8091"}), "ws://127.0.0.1:8091")
        for bad in ("ws://relay.example", "https://relay.example", "relay.example", "wss://"):
            with self.assertRaises(ValueError):
                pb.remote_relay_url({"SINKO_RELAY": bad})



# ---------------------------------------------------------------- 3.4.2: what the second review of 3.4.1 found

class PairingTakesJsonOnly(HttpServer):
    """A pairing (and an unpairing at home) must come as JSON, as the app sends it. A web page that a family member opens at home
    can POST to the box's port without asking first only as a form or plain text ("simple" requests); with this it gets 415 and
    uses up no pairing try. A JSON POST from a page needs a preflight, which this server never answers."""

    def raw(self, path, body, ctype):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"sid": self.sid}
        if ctype is not None:
            headers["Content-Type"] = ctype
        conn.request("POST", path, body=body, headers=headers)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, (json.loads(data) if data else None)

    def test_a_form_or_text_post_is_refused_before_it_is_counted(self):
        body = json.dumps({"v": 1, "phoneKey": Phone().key_b64})
        for ctype in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", "application/jsonx"):
            for _ in range(6):
                status, answer = self.raw("/remote/v1/pair", body, ctype)
                self.assertEqual(status, 415, ctype)
                self.assertEqual(answer["error"]["key"], "unsupported_media_type")
            self.assertEqual(self.raw("/remote/v1/unpair", json.dumps({"v": 1, "id": "0" * 16}), ctype)[0], 415, ctype)
        self.assertEqual(len(self.agent.pair_tries), 0, "no try was counted")
        self.assertEqual(self.agent.store.phones(), [])
        for ctype in ("application/json", "application/json; charset=utf-8", "Application/JSON"):
            self.assertEqual(self.raw("/remote/v1/pair", json.dumps({"v": 1, "phoneKey": Phone().key_b64}), ctype)[0], 200, ctype)

    def test_pihole_not_answering_a_pairing_is_said_so_and_not_counted_as_a_failure(self):
        self.pihole.outage_until = time.time() + 3600
        status, answer = self.raw("/remote/v1/pair", json.dumps({"v": 1, "phoneKey": Phone().key_b64}), "application/json")
        self.assertEqual((status, answer["error"]["key"]), (503, "pihole_unreachable"))
        self.assertEqual(len(self.agent.pair_tries), 0, "not a failed try")
        self.pihole.outage_until = 0

    def test_tries_are_counted_by_the_address_they_come_from(self):
        for _ in range(5):
            self.assertEqual(self.raw("/remote/v1/pair", "{}", "application/json")[0], 400)
        self.assertEqual(list(self.agent.pair_tries_from), ["127.0.0.1"])
        self.assertEqual(self.raw("/remote/v1/pair", "{}", "application/json")[0], 429)


class TheGuardAndItsJournal(AgentCase):
    """What the agent remembers of Pi-hole's answer about its password, and what it writes to the journal."""

    def setUp(self):
        super().setUp()
        self.clock = [5000.0]
        self.agent = pb.RemoteAgent(self.agent.store, base_url=self.agent.base, relay_url=None, clock=lambda: self.now,
                                    password=mock_pihole.PASSWORD, monotonic=lambda: self.clock[0])

    def down(self, yes=True):
        self.pihole.outage_until = time.time() + 3600 if yes else 0

    def test_half_an_hour_is_counted_from_the_first_ask_pihole_did_not_answer(self):
        # 3.4.1 counted from Pi-hole's last answer: after half an hour with no question (no phone used, box.json's answer kept),
        # the first ask that went unanswered already counted as "cannot pair", and box.json said null.
        self.assertIs(self.agent.can_pair(), True)
        self.clock[0] += 3 * pb.REMOTE_GUARD_UNKNOWN_MAX
        self.down()
        self.assertIsNone(self.agent.can_pair(), "one unanswered ask is not known yet")
        self.clock[0] += pb.REMOTE_GUARD_UNKNOWN_MAX - 1
        self.assertIsNone(self.agent.can_pair(), "nor is every unanswered ask after it, until half an hour has passed")
        self.clock[0] += 1
        self.assertIs(self.agent.can_pair(), False, "half an hour after the first")
        self.down(False)
        self.assertIs(self.agent.can_pair(), True, "an answer clears it")
        self.clock[0] += pb.REMOTE_GUARD_EVERY
        self.down()
        self.assertIsNone(self.agent.can_pair(), "and the next silence is counted from its own first ask")

    def test_a_fresh_agent_whose_pihole_never_answers_cannot_pair_after_half_an_hour(self):
        self.down()
        self.assertIsNone(self.agent.can_pair())
        self.clock[0] += pb.REMOTE_GUARD_UNKNOWN_MAX
        self.assertIs(self.agent.can_pair(), False)

    def test_every_answer_is_remembered_from_when_it_was_asked(self):
        # A slow "it wants a password" must not be trusted for longer than a quick one (it is as old as its question).
        real = self.agent._auth

        def slow(sid):
            self.clock[0] += 15                            # Pi-hole took 15 s to answer
            return real(sid)
        self.agent._auth = slow
        self.assertIs(self.agent.guarded(), True)
        self.assertEqual(self.agent._guard[0], 5000.0, "stamped with the time of the question")
        self.agent._auth = real
        self.pihole.pwhash = ""
        self.clock[0] = 5000.0 + pb.REMOTE_GUARD_EVERY
        self.assertIs(self.agent.guarded(), False, "a minute after the question, asked again")

    def test_an_older_question_answered_late_does_not_undo_a_newer_answer(self):
        self.agent._guard, self.agent._guard_said = (6000.0, False), False
        self.clock[0] = 5990.0                             # a question asked before the answer the agent has now
        self.agent._guard_kept = lambda fresh: None
        with self.assertLogs(pb.log, logging.INFO) as logs:
            pb.log.info("only this")
            self.assertIs(self.agent.guarded(), False, "the newer answer stands, also for this request")
            self.down()
            self.assertIs(self.agent.guarded(), False, "and a late failure does not undo it either")
        self.assertEqual([r.getMessage() for r in logs.records], ["only this"], "and the journal is told nothing")
        self.assertEqual(self.agent._guard, (6000.0, False))
        self.assertIsNone(self.agent._guard_silent_since)

    def test_after_pihole_answers_again_the_journal_also_says_whether_it_wants_a_password(self):
        self.pihole.pwhash = ""
        with self.assertLogs(pb.log, logging.INFO) as logs:
            self.assertIs(self.agent.guarded(), False)
            self.down()
            self.clock[0] += pb.REMOTE_GUARD_EVERY
            self.assertIsNone(self.agent.guarded())
            self.down(False)
            self.pihole.pwhash = mock_pihole.mock_hash(mock_pihole.PASSWORD)
            self.clock[0] += pb.REMOTE_GUARD_EVERY
            self.assertIs(self.agent.guarded(), True)
        said = [r.getMessage() for r in logs.records]
        self.assertEqual(len(said), 4, said)
        self.assertIn("answers the agent again", said[2])
        self.assertIn("asks this machine for a password again", said[3])

    def test_the_journal_says_when_pihole_stops_and_starts_answering_once_each(self):
        with self.assertLogs(pb.log, logging.INFO) as logs:
            self.assertIs(self.agent.can_pair(), True)
            self.down()
            for _ in range(5):
                self.clock[0] += pb.REMOTE_GUARD_EVERY
                self.assertIsNone(self.agent.can_pair())
            self.down(False)
            for _ in range(3):
                self.clock[0] += pb.REMOTE_GUARD_EVERY
                self.assertIs(self.agent.can_pair(), True)
            self.pihole.pwhash = ""
            for _ in range(3):
                self.clock[0] += pb.REMOTE_GUARD_EVERY
                self.assertIs(self.agent.can_pair(), False)
            self.pihole.pwhash = mock_pihole.mock_hash(mock_pihole.PASSWORD)
            self.clock[0] += pb.REMOTE_GUARD_EVERY
            self.agent.can_pair()
        said = [(r.levelname, r.getMessage().split(":")[1].strip()[:30]) for r in logs.records if r.name == pb.log.name]
        self.assertEqual([lvl for lvl, _ in said], ["WARNING", "INFO", "WARNING", "INFO"], said)
        self.assertIn("did not answer", logs.records[0].getMessage())
        self.assertIn("answers the agent again", logs.records[1].getMessage())

    def test_from_away_a_pihole_that_does_not_answer_is_said_so(self):
        # 3.4.1 told the parent "The box needs a password before it can be reached from away" when Pi-hole did not answer.
        phone, status, _ = self.pair()
        self.assertEqual(status, 200)
        self.clock[0] += pb.REMOTE_GUARD_EVERY
        self.down()
        answer, _ = self.ask(phone, p="/api/groups", headers={"sid": self.sid})
        body = json.loads(base64.b64decode(answer["b"]))
        self.assertEqual((answer["s"], body["error"]["key"]), (503, "pihole_unreachable"))
        self.down(False)
        self.pihole.pwhash = ""
        self.clock[0] += pb.REMOTE_GUARD_EVERY
        answer, _ = self.ask(phone, p="/api/groups", headers={"sid": self.sid})
        self.assertEqual((answer["s"], json.loads(base64.b64decode(answer["b"]))["error"]["key"]), (503, "remote_unsafe"))


class BoxJsonKeepsOnlyWhatItWrites(unittest.TestCase):
    def test_a_hand_edit_equal_to_it_in_python_is_not_kept(self):
        for odd in ({"v": True, "port": pb.REMOTE_PORT}, {"v": 1.0, "port": pb.REMOTE_PORT}, {"v": 1, "port": float(pb.REMOTE_PORT)},
                    {"v": 1, "port": pb.REMOTE_PORT, "x": 1}):
            with unittest.mock.patch.object(pb, "remote_ready", lambda: None):
                info = pb.box_info({}, ip=None, mdns=False, before={"v": 1, "remote": odd})
            self.assertIsNone(info["remote"], odd)
        with unittest.mock.patch.object(pb, "remote_ready", lambda: None):
            info = pb.box_info({}, ip=None, mdns=False, before={"v": 1, "remote": {"v": 1, "port": pb.REMOTE_PORT}})
        self.assertEqual(info["remote"], {"v": 1, "port": pb.REMOTE_PORT})


class TheLooksAtThePhones(AgentCase):
    """The agent's look every 30 s (the page's removals, and the relay connection following the phones)."""

    def run_looks(self, n, phones_reads=None, mirror=None):
        """Runs _mirror_run for `n` looks; returns how long it waited after each."""
        waits = []
        agent = self.agent
        agent.link = unittest.mock.Mock()
        if mirror is not None:
            agent.mirror_once = mirror
        if phones_reads is not None:
            reads = list(phones_reads)
            agent.store.phones = lambda: reads.pop(0) if len(reads) > 1 else reads[0]

        class Wake:
            def clear(self):
                pass

            def set(self):
                pass

            def wait(self, seconds):
                waits.append(seconds)
                if len(waits) >= n:
                    agent._stopping = True
        agent._mirror_wake = Wake()
        with self.assertLogs(pb.log, logging.INFO) as logs:
            pb.log.info("looks")
            agent._mirror_run()
        return waits, agent.link.want.call_args_list, logs

    def test_an_error_in_a_look_does_not_end_the_looks(self):
        # 3.4.1 caught transport errors only: anything else (a thread that cannot start, a Pi-hole answer nested too deep) ended
        # the looks for good, and with them the relay connection following the phones and the page's removals.
        calls = []

        def mirror():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("can't start new thread")
            if len(calls) == 2:
                raise RecursionError("maximum recursion depth exceeded")
            return False
        try:
            waits, wants, logs = self.run_looks(3, mirror=mirror, phones_reads=[[{"key": "k"}]])
        except (RuntimeError, RecursionError) as err:
            self.fail("the looks ended: %r" % err)
        self.assertEqual(len(calls), 3, "it looked again after each")
        self.assertEqual([c.args for c in wants], [(True,)] * 3, "and the relay connection followed the phones each time")
        self.assertEqual(waits[:2], [pb.REMOTE_MIRROR_EVERY] * 2, "and soon")
        self.assertTrue(any("list of phones failed" in r.getMessage() for r in logs.records))

    def test_the_phones_are_read_once_per_look(self):
        # A forget-all between two reads left the connection up (first read: phones) and the next look an hour away (second: none).
        waits, wants, _ = self.run_looks(1, phones_reads=[[{"key": "k"}], []], mirror=lambda: False)
        self.assertEqual([c.args for c in wants], [(True,)])
        self.assertEqual(waits, [pb.REMOTE_MIRROR_EVERY], "it looks again soon, and then sees the phones are gone")


class TheRelayConnectionsWake(unittest.TestCase):
    def test_a_wake_for_a_connection_that_is_kept_is_not_left_over(self):
        # The last phone unpaired and another paired while the connection was being made: both wakes are for the connection that
        # is now there. Left set, the next round (after that connection ends) came at once, with no back-off and no jitter.
        link = pb.RelayLink("ws://127.0.0.1:9/v1/box", b"s" * 32, lambda *a: None, backoff=(30, 30))
        connects = []

        class FakeWs:
            def __init__(self, url):
                connects.append(time.monotonic())
                if len(connects) == 1:
                    link.want(False)
                    link.want(True)

            def send_text(self, text):
                pass

            def serve(self, on_text, on_binary):
                raise pb.WebSocketClosed("the relay closed it")

            def close(self):
                pass
        with unittest.mock.patch.object(pb, "WebSocketLink", FakeWs):
            link.want(True)
            time.sleep(1.0)
            n = len(connects)
            link.want(False)
        self.assertEqual(n, 1, "no second connection within a second of the first one ending: it waits its back-off")


class TheLatestRequestIsKeptOnDisk(AgentCase):
    """The board has no battery-backed clock: after a power cut it starts at the time it last saved, which can be minutes before
    the last requests it carried out. A relay that kept one of them could hand it over again, and it would be new to the clock.
    The agent writes down the latest `ts` it carried out (at most once a minute), and refuses anything up to it after a start."""

    def setUp(self):
        super().setUp()
        self.phone, status, _ = self.pair()
        self.assertEqual(status, 200)
        self.mono = 100.0

    def new_agent(self):
        return pb.RemoteAgent(pb.RemoteStore(self.dir), base_url=self.agent.base, relay_url=None, clock=lambda: self.now,
                              password=mock_pihole.PASSWORD, monotonic=lambda: self.mono)

    def send(self, agent, ts, e=None):
        msg1, finish = self.phone.request(agent.box_public, p="/api/groups", headers={"sid": self.sid}, ts=ts, ephemeral=e)
        return msg1, json.loads(finish(agent.handle_frame(pb.noise_frame(msg1))[1:]))

    def test_after_a_power_cut_a_request_from_before_it_is_stale_and_the_apps_retry_passes(self):
        agent = self.new_agent()
        mark = os.path.join(self.dir, pb.REMOTE_TS_MARK_FILE)
        self.assertEqual(self.send(agent, self.now)[1]["s"], 200)
        self.assertTrue(os.path.exists(mark), "the latest request is written down")
        self.assertEqual(read_text(mark), "%d\n" % math.ceil(self.now))
        made = self.now + 30
        self.now += 30
        e = os.urandom(32)
        msg1, answer = self.send(agent, made, e)
        self.assertEqual(answer["s"], 200)
        self.assertEqual(read_text(mark), "%d\n" % math.ceil(self.NOW), "not written again within the minute")
        self.now += 60
        self.assertEqual(self.send(agent, self.now)[1]["s"], 200)
        self.assertEqual(read_text(mark), "%d\n" % math.ceil(self.now), "a minute later it is")
        cut = self.now
        # The power goes; the box starts with the clock it saved minutes before the requests above.
        self.now, self.mono = self.NOW - 120, 5.0
        again = self.new_agent()
        self.now, self.mono = self.NOW - 100, 25.0
        _, finish = self.phone.request(again.box_public, p="/api/groups", headers={"sid": self.sid}, ts=made, ephemeral=e)
        replayed = json.loads(finish(again.handle_frame(pb.noise_frame(msg1))[1:]))
        self.assertEqual(replayed, {"v": 1, "e": "stale", "now": math.ceil(cut) + 1},
                         "inside the five minutes of the box's clock, after its start, but not after what was carried out")
        self.assertEqual(self.send(again, replayed["now"])[1]["s"], 200, "the app's one retry, with the `now` it was given, passes")

    def test_a_clock_far_behind_the_mark_lets_nothing_through_until_it_is_set(self):
        # Measured from the mark instead, what passed while the clock was behind was never written down (its `ts` stayed at the
        # mark) and could be played again after another restart. The relay needs the internet, so does the time server.
        agent = self.new_agent()
        self.assertEqual(self.send(agent, self.now)[1]["s"], 200)
        mark = math.ceil(self.now)
        cut = self.now
        self.now, self.mono = self.NOW - 1200, 5.0
        again = self.new_agent()
        self.mono += 1
        _, first = self.send(again, cut + 30)
        self.assertEqual(first, {"v": 1, "e": "stale", "now": mark + 1})
        self.assertEqual(self.send(again, first["now"])[1]["e"], "stale", "the retry too, while the clock is that far behind")
        self.now = cut + 60                                 # the clock is set
        self.assertEqual(self.send(again, self.now)[1]["s"], 200)

    def test_a_mark_that_cannot_be_written_is_tried_again_a_minute_later_not_at_every_request(self):
        agent = self.new_agent()
        tries = []

        def fail(ts):
            tries.append(ts)
            raise OSError(30, "Read-only file system")
        agent.store.save_ts_mark = fail
        with self.assertLogs(pb.log, logging.WARNING):
            for i in range(5):
                self.assertEqual(self.send(agent, self.now + i)[1]["s"], 200)
        self.assertEqual(len(tries), 1)

    def test_a_restart_with_the_clock_right_costs_nothing(self):
        agent = self.new_agent()
        self.assertEqual(self.send(agent, self.now)[1]["s"], 200)
        self.now += 5
        self.mono += 5
        again = self.new_agent()
        self.now += 1
        self.mono += 1
        self.assertEqual(self.send(again, self.now)[1]["s"], 200)

    def test_a_mark_far_ahead_of_the_clock_is_not_used(self):
        # From a clock that was hours ahead once: it would refuse every phone until the clock caught up.
        pb.RemoteStore(self.dir).save_ts_mark(int(self.now) + pb.REMOTE_TS_MARK_AHEAD_MAX + 60)
        agent = self.new_agent()
        self.assertEqual(agent.ts_floor, 0)
        self.assertEqual(self.send(agent, self.now)[1]["s"], 200)

    def test_a_damaged_mark_is_none(self):
        os.makedirs(self.dir, exist_ok=True)
        for text in ("", "x", "-5", "1e9", "12345678901234567890"):
            with open(os.path.join(self.dir, pb.REMOTE_TS_MARK_FILE), "w") as fh:
                fh.write(text)
            self.assertEqual(pb.RemoteStore(self.dir).ts_mark(), 0, text)


if __name__ == "__main__":
    unittest.main()
