"""`tendril pair <ssh-name>` (v0.3.3): the way to a machine read out of this
computer's own ssh configuration, and the routed pairing code it goes into.

ssh and ssh-keygen are a dict of canned answers; nothing connects. Stdlib only.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO, "bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)
import tendril_enroll as te  # noqa: E402
import tendril_link as tl  # noqa: E402
import tendril_route as tr  # noqa: E402

KEY = "AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43
JKEY = "AAAAC3NzaC1lZDI1NTE5AAAAI" + "B" * 43
FP = te.fingerprint_of_pubkey_line("ssh-ed25519 " + KEY)
JFP = te.fingerprint_of_pubkey_line("ssh-ed25519 " + JKEY)
CFG = {
    "workbench": "user dev\nhostname 127.0.0.1\nport 2222\nhostkeyalias bench\nproxyjump gate\n",
    "gate": "user sam\nhostname jump.example\nport 1122\n",
    "plain": "user dev\nhostname plain.example\nport 22\n",
    "odd": "user dev\nhostname odd.example\nport 22\nproxycommand nc x 1\n",
    "far": "user dev\nhostname h\nport 22\nproxyjump gate,workbench\n",
    "far2": "user dev\nhostname h\nport 22\nproxyjump workbench\n",
    "word": "user dev\nhostname h.example\nport 22\nproxyjump ann@gate:2200\n",
}
KNOWN = {"bench": KEY, "[jump.example]:1122": JKEY, "[jump.example]:2200": JKEY,
         "plain.example": KEY, "h.example": KEY}


class Resolve(unittest.TestCase):
    def setUp(self):
        self.known, self.calls = dict(KNOWN), []

    def run_(self, argv):
        self.calls.append(argv)
        if argv[:2] == ["ssh", "-G"]:
            text = CFG.get(argv[-1], "")
            return text + "userknownhostsfile " + __file__ + "\n" if text else ""
        name = argv[argv.index("-F") + 1]
        return "# Host %s found: line 1\n%s ssh-ed25519 %s\n" % (name, name, self.known[name]) \
            if name in self.known else ""

    def test_a_machine_behind_a_jump_host(self):
        self.assertEqual(tr.resolve("workbench", self.run_), {
            "name": "workbench", "user": "dev", "address": "127.0.0.1:2222",
            "jump": "sam@jump.example:1122", "jump_key": JFP, "key": FP})
        self.assertTrue(all(c[0] == "ssh-keygen" or c[1] == "-G" for c in self.calls),
                        "reading the way connects to nothing")

    def test_direct_and_spelled_out_jumps(self):
        self.assertEqual(tr.resolve("plain", self.run_)["jump"], None)
        self.assertEqual(tr.resolve("word", self.run_)["jump"], "ann@jump.example:2200")

    def test_what_cannot_be_carried_is_refused_in_words(self):
        for name, say in (("odd", "ProxyCommand"), ("far", "more than one jump"),
                          ("far2", "more than one jump"), ("nobody", "does not know"),
                          ("-oProxyCommand=x", "not an ssh name"), ("a;b", "not an ssh name")):
            with self.subTest(name):
                with self.assertRaisesRegex(tr.RouteError, say):
                    tr.resolve(name, self.run_)

    def test_a_key_this_computer_never_verified_is_never_vouched_for(self):
        for missing in ("bench", "[jump.example]:1122"):
            with self.subTest(missing):
                self.known = {k: v for k, v in KNOWN.items() if k != missing}
                with self.assertRaisesRegex(tr.RouteError, "not verified"):
                    tr.resolve("workbench", self.run_)


class RoutedCode(unittest.TestCase):
    def code(self, **over):
        kw = dict(enroll_topic="tendril-enroll-" + "a" * 24, enroll_secret="b" * 32, hostkey_fp=FP,
                  address="127.0.0.1:2222", jump="sam@jump.example:1122", jump_fp=JFP)
        kw.update(over)
        return tl.pairing_code_v3("atelier", "workbench", "dev", "https://ntfy.sh", "topic", **kw)

    def test_round_trip(self):
        doc = tl.decode_pairing(self.code())
        self.assertEqual((doc["s"], doc["a"], doc["j"], doc["g"], doc["f"]),
                         ("workbench", "127.0.0.1:2222", "sam@jump.example:1122", JFP, FP))
        self.assertNotIn("j", tl.decode_pairing(self.code(jump=None, jump_fp=None)))
        self.assertNotIn("a", tl.decode_pairing(self.code(address=None, jump=None, jump_fp=None)))

    def test_half_a_route_is_no_route(self):
        for over in (dict(address=None), dict(jump_fp=None), dict(jump=None), dict(hostkey_fp=None),
                     dict(address="x"), dict(address="x:0"), dict(address="x:70000"), dict(jump="jump:22"),
                     dict(jump="a@b:c"), dict(jump="a@b;id:22"), dict(jump_fp="SHA256:x"),
                     dict(address="x:22\n")):
            with self.subTest(over):
                with self.assertRaises(tl.LinkError):
                    self.code(**over)


if __name__ == "__main__":
    unittest.main()
