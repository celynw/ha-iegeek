import unittest

from custom_components.iegeek.runtime.vendor_session import VendorSession


class VendorSessionTest(unittest.TestCase):
    def setUp(self):
        self.session = VendorSession("client", "camera", "media")
        self.route = {"ip": "192.0.2.1", "port": 18675}
        self.status("dormancy", {"keepalive": self.route})

    def status(self, state, contact=None, camera="camera"):
        return self.session.receive(0xC7, dict(action="status", status=state,
                                               uuid=camera, contact=contact))

    def test_combined_and_attach_only(self):
        local = {"ip": ["192.0.2.2"], "port": 16685}
        first = self.session.wake("one", local=local, local_sid="local")
        self.assertEqual(first["params"], dict(local=local, sid="local",
                                              attach={"awaken_type": 1}))
        self.assertEqual(first["contact"], dict(self.route, node="dev", domain="camera",
                                               transport="tcp", type="binary"))
        self.assertIsNone(self.session.receive(0xD1, first))
        self.assertEqual(self.session.wake("two")["params"], {"attach": {"awaken_type": 1}})
        self.assertIsNone(self.status("online", camera="other"))
        ack = dict(sid="one", contact=self.route)
        self.assertEqual(self.session.receive(0xD1, ack), "ack")
        self.assertIsNone(self.session.receive(0xD1, ack))
        with self.assertRaises(RuntimeError):
            self.session.option()
        self.status("online")
        self.assertEqual(self.session.receive(0xD1, dict(ack, sid="two")), "ack")
        self.assertEqual(self.session.status, "online")

    def test_online_split_with_late_ack(self):
        self.status("online", self.route)
        local = {"ip": ["192.0.2.2"], "port": 16685}
        first = self.session.wake("one", local=local, local_sid="local")
        self.assertEqual(first["params"], {"sid": "local", "local": local})
        self.assertEqual(self.session.wake("two")["params"], {"attach": {"awaken_type": 1}})
        answer = self.negotiate()
        for sid in ("one", "two"):
            ack = dict(sid=sid, contact=self.route)
            self.assertEqual(self.session.receive(0xD1, ack), "ack")
        self.assertEqual(self.session.receive(0xC6, answer), "answer")

    def test_route_replacement(self):
        self.status("dormancy", self.route)
        self.assertEqual(self.session.wake("one")["contact"]["port"], 18675)
        with self.assertRaises(ValueError):
            self.session.wake("one")
        self.status("dormancy")
        with self.assertRaises(RuntimeError):
            self.session.wake("two")

    def negotiate(self):
        self.status("online")
        option = self.session.option()
        self.assertIsNone(self.session.receive(0xC6, option))
        response = dict(option, coturn_ip="192.0.2.3", coturn_port=3478,
                        username="fixture", pwd="fixture")
        self.assertIsNone(self.session.receive(0xC6, dict(response, sid="old")))
        self.assertEqual(self.session.receive(0xC6, response), "option")
        offer = self.session.offer("local", channel=0, stream_type=1, tag="tag")
        self.assertEqual(offer, dict(cmd="offer", sid="media", caller="client",
                                     callee="camera", sdp="local", channel=0,
                                     stream_type=1, tag="tag"))
        return dict(cmd="answer", sid="media", caller="client", callee="camera", sdp="peer")

    def test_answer_matching(self):
        answer = self.negotiate()
        self.assertIsNone(self.session.receive(0xC6, dict(answer, callee="other")))
        self.assertEqual(self.session.receive(0xC6, answer), "answer")
        self.assertIsNone(self.session.receive(0xC6, answer))

    def test_dormancy_invalidates_offer(self):
        answer = self.negotiate()
        self.status("dormancy")
        self.status("online")
        self.assertIsNone(self.session.receive(0xC6, answer))


class RelayTagTest(unittest.TestCase):
    def test_pre_answer_frame(self):
        from custom_components.iegeek.runtime.vendor_session import relay_tag_request
        self.assertEqual(relay_tag_request("0000000001"), bytes.fromhex(
            "e6a1b1c6d1e61000 30303030303030303031 040100000000 e69d"))

    def test_bad_tags(self):
        from custom_components.iegeek.runtime.vendor_session import relay_tag_request
        for tag in ("", "123456789", "12345678901", "123456789é", "123456789\n", None):
            with self.assertRaises(ValueError):
                relay_tag_request(tag)
