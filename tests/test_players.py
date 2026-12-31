"""Movies, episodes, catch-up, Xtream and shared live, in the real program with a made-up provider.

One headless XCstream per kind of source. The provider notes every connection, and for how long."""
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILE = bytes(range(256)) * 40000   # 10 MB
FFMPEG = shutil.which("ffmpeg")
XMLTV = """<?xml version="1.0"?><tv><channel id="news"><display-name>News</display-name></channel>
<programme start="20200101000000 +0000" stop="20380101000000 +0000" channel="news"><title>The Show</title></programme></tv>"""


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


class Provider(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, live):
        super().__init__(("127.0.0.1", 0), Answer)
        self.live, self.lock, self.asked, self.now, self.most = live, threading.Lock(), [], {}, {}
        self.here = "http://127.0.0.1:%d" % self.server_address[1]
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, *a):
        pass

    def m3u(self):
        rows = [("News, Local", "News", f"{self.here}/live/me/word/71.ts", 'tvg-id="news" catchup="xc" catchup-days="3"'),
                ("Sport", "Sport, Live", f"{self.here}/live/me/word/5.ts", 'tvg-id="sport" tvg-chno="9"'),
                ("The Film", "Films", f"{self.here}/movie/me/word/9.mp4", "")]
        return "#EXTM3U\n" + "".join(f'#EXTINF:-1 {more} group-title="{group}",{name}\n{url}\n' for name, group, url, more in rows)


class Answer(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def give(self, data, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def do_GET(self):
        p, path = self.server, self.path.split("?")[0]
        if path == "/list.m3u":
            return self.give(p.m3u().encode(), "audio/x-mpegurl")
        if path == "/xmltv.php":
            return self.give(XMLTV.encode(), "application/xml")
        if path == "/player_api.php":
            action = (re.search(r"action=(\w+)", self.path) or [0, ""])[1]
            return self.give(json.dumps({
                "": {"user_info": {"auth": 1, "status": "Active", "username": "me", "password": "word"}, "server_info": {"timezone": "UTC", "url": "provider"}},
                "get_live_categories": [{"category_id": "51", "category_name": "News"}, {"category_id": "5", "category_name": "Sport, Live"}],
                "get_live_streams": [{"stream_id": 71, "name": "News, Local", "category_id": "51", "epg_channel_id": "news", "tv_archive": 1, "tv_archive_duration": "3", "stream_icon": "http://logos/me-tv.png"},
                                     {"stream_id": 5, "name": "Sport", "category_id": "5", "epg_channel_id": "sport"}],
                "get_vod_streams": [{"stream_id": 9, "name": "The Film", "container_extension": "mp4", "direct_source": f"{p.here}/movie/me/word/9.mp4"}],
                "get_vod_info": {"movie_data": {"name": "The Film"}},
            }.get(action, [])).encode())
        with p.lock:
            p.asked.append(self.path)
            p.now[path] = p.now.get(path, 0) + 1
            p.most[path] = max(p.most.get(path, 0), p.now[path])
        try:
            self.stream(path)
        except OSError:
            pass
        finally:
            self.close_connection = True
            with p.lock:
                p.now[path] -= 1

    def stream(self, path):
        if path.startswith("/live/"):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Connection", "close")
            self.end_headers()
            began, at, data = time.time(), 0, self.server.live
            while at < len(data):
                to = min(len(data), int((time.time() - began + 3) * len(data) / 60) // 188 * 188)
                self.wfile.write(data[at:to])
                at = to
                time.sleep(0.1)
            return
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
        a, b = (int(m[1]), min(int(m[2] or len(FILE) - 1), len(FILE) - 1)) if m else (0, len(FILE) - 1)
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(b - a + 1))
        if m:
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(FILE)}")
        self.end_headers()
        while a <= b:
            a += self.wfile.write(FILE[a:min(b + 1, a + 65536)])


@unittest.skipUnless(FFMPEG, "needs FFmpeg")
class Base:
    TUNERS = 2

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="xcstream-players-"))
        live = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25", "-f", "lavfi", "-i", "sine=r=48000",
                               "-t", "60", "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-pix_fmt", "yuv420p", "-b:v", "1M", "-minrate", "1M", "-maxrate", "1M",
                               "-bufsize", "1M", "-nal-hrd", "cbr", "-c:a", "aac", "-f", "mpegts", "pipe:1"], capture_output=True, check=True).stdout
        cls.provider, cls.port, cls.web = Provider(live), free_port(), free_port()
        config, env = cls.dir / "XCstream.json", {"HOME": str(cls.dir), "PATH": os.environ["PATH"], "TMPDIR": str(cls.dir), "LANG": "C.UTF-8"}
        run = [sys.executable, "-B", str(ROOT / "xcstream_main.py")]
        subprocess.run([*run, "--generate-config", str(config)], env=env, check=True, capture_output=True)
        d = json.loads(config.read_text())
        d.update(proxy_port=cls.port, dashboard_port=cls.web, available_tuners=cls.TUNERS, buffer_dir=str(cls.dir / "buffer"), log_file=str(cls.dir / "log"),
                 ffmpeg_path=FFMPEG, ffprobe_path=shutil.which("ffprobe"), min_serve_bytes=65536, **cls.source())
        config.write_text(json.dumps(d))
        cls.program = subprocess.Popen([*run, "--headless", "--config", str(config)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        for _ in range(300):
            try:
                if cls.get("/epg.xml")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.2)
        raise RuntimeError((cls.dir / "log").read_text()[-2000:])

    @classmethod
    def tearDownClass(cls):
        cls.program.terminate()
        try:
            cls.program.wait(30)
        finally:
            cls.program.kill()
            cls.provider.shutdown()
            cls.provider.server_close()
            shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def open(cls, path, port=None, method="GET", body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port or cls.web, timeout=30)
        c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        return c, c.getresponse()

    @classmethod
    def get(cls, path, port=None, method="GET", body=None, **headers):
        c, r = cls.open(path, port, method, body, **headers)
        try:
            return r.status, r.read(), r.headers
        finally:
            c.close()

    def tuners(self):
        return [t for t in json.loads(self.get("/api/status.json")[1])["tuners"] if t["status"] not in ("IDLE", "DEAD")]

    def until(self, what, seconds=15):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, self.tuners())
            time.sleep(0.1)

    def setUp(self):
        self.until(lambda: not self.tuners())
        with self.provider.lock:
            self.provider.asked.clear()
            self.provider.most.clear()

    # ---- the same for each source
    def test_playlist(self):
        text = self.get("/playlist.m3u")[1].decode()
        self.assertEqual(text, self.get("/get.php?username=a&password=b", self.port)[1].decode())
        self.assertIn('group-title="News"', text)
        self.assertIn('group-title="Sport, Live"', text)
        self.assertRegex(text, r'catchup="xc" catchup-days="3".*,News, Local\nhttp://[^/]+/live/xcstream/xcstream/' + self.NEWS + r"\.ts\n")
        self.assertRegex(text, r",Sport\nhttp://[^/]+/watch/" + self.SPORT + "\n")
        self.assertNotIn("me/word", text)

    def test_signing_in_and_lists(self):
        for port in (self.port, self.web):
            code, body, _ = self.get("/player_api.php?username=a&password=b", port, Host="tv.test:99")
            d = json.loads(body)
            self.assertEqual((code, d["user_info"]["username"], d["server_info"]["url"], d["server_info"]["port"]), (200, "a", "tv.test", "99"))
        posted = json.loads(self.get("/player_api.php", method="POST", body="username=a&password=b")[1])
        self.assertEqual(posted["user_info"]["auth"], 1)
        rows = json.loads(self.get("/player_api.php?username=a&password=b&action=get_live_streams")[1])
        self.assertEqual([str(r["stream_id"]) for r in rows], [self.NEWS, "5"])
        self.assertNotIn(b"me/word", self.get("/player_api.php?username=a&password=b&action=get_vod_streams")[1])
        self.assertIn(b"The Show", self.get("/xmltv.php?username=a&password=b")[1])

    def test_movie_and_skipping_are_one_tuner_and_one_connection(self):
        movie, held = f"/movie/a/b/{self.MOVIE}.mp4", []
        for at in (0, 9_000_000, 4_000_000, 123):
            c, r = self.open(movie, Range=f"bytes={at}-")
            held.append((c, r))   # left open, as some players do
            self.assertEqual((r.status, r.headers["Content-Range"]), (206, f"bytes {at}-{len(FILE) - 1}/{len(FILE)}"))
            self.assertEqual(r.read(70000), FILE[at:at + 70000])
            self.assertEqual([t["status"] for t in self.tuners()], ["PASS"])
        self.until(lambda: self.tuners()[0]["title"] == "The Film")
        self.assertEqual((self.tuners()[0]["display_status"], self.tuners()[0]["channel"]), ("● VOD", "Movie"))
        time.sleep(3)   # the Watchdog leaves it alone
        self.assertEqual([t["status"] for t in self.tuners()], ["PASS"])
        for c, r in held:
            r.close(), c.close()
        self.assertEqual(max(self.provider.most.values()), 1)
        self.until(lambda: not self.tuners(), 6)

    def test_catch_up(self):
        code, body, _ = self.get(f"/timeshift/a/b/60/2026-01-02:03-04/{self.NEWS}.ts")
        self.assertEqual((code, body), (200, FILE))
        self.assertEqual(self.provider.asked, ["/timeshift/me/word/60/2026-01-02:03-04/71.ts"])
        self.until(lambda: self.tuners()[0]["title"].startswith("The Show, Fri Jan 2, "))
        self.assertEqual((self.tuners()[0]["display_status"], self.tuners()[0]["channel"]), ("● CATCH-UP", "News, Local"))

    def test_when_full_the_provider_is_not_asked(self):
        held = [self.open(f"/movie/a/b/{self.MOVIE}.mp4", X_Forwarded_For=f"10.0.0.{i}") for i in range(self.TUNERS)]
        self.assertEqual([r.status for _, r in held], [200] * self.TUNERS)
        before = len(self.provider.asked)
        for path in (f"/movie/a/b/{self.MOVIE}.mp4", f"/live/a/b/{self.NEWS}.ts"):
            code, _, headers = self.get(path, X_Forwarded_For="10.0.0.9")
            self.assertEqual(code, 503)
        self.assertEqual(len(self.provider.asked), before)
        for c, r in held:
            r.close(), c.close()

    def test_live_is_shared(self):
        a = self.open(f"/live/a/b/{self.NEWS}.ts", X_Forwarded_For="10.0.0.1")
        self.assertEqual(a[1].status, 200)
        got = a[1].read(188 * 2000)
        self.assertEqual(got[::188], b"G" * 2000)
        b = self.open(f"/watch/{self.WATCH}", self.port)
        self.assertEqual(b[1].read(188 * 500)[::188], b"G" * 500)
        self.until(lambda: [t["status"] for t in self.tuners()] == ["STREAMING"])
        self.assertEqual(self.provider.now["/live/me/word/71.ts"], 1)
        a[1].close(), a[0].close()
        self.assertEqual(len(b[1].read(188 * 500)), 188 * 500)
        self.assertEqual(len(self.tuners()), 1)
        b[1].close(), b[0].close()
        self.assertIn("Peer 10.0.0.1 requested stream", (self.dir / "log").read_text())

    def test_from_a_movie_to_live_with_the_last_tuner(self):
        other = self.open(f"/movie/a/b/{self.MOVIE}.mp4", X_Forwarded_For="10.0.0.1")
        self.assertEqual(self.get(f"/movie/a/b/{self.MOVIE}.mp4", Range="bytes=0-9")[1], FILE[:10])
        self.assertEqual(len(self.tuners()), 2)
        c, r = self.open(f"/live/a/b/{self.NEWS}.ts")
        self.assertEqual(r.status, 200)
        for x in (r, c, other[1], other[0]):
            x.close()

    def test_what_is_not_there(self):
        for path, code in (("/live/a/b/12345.ts", 404), ("/watch/nothing", 404), ("/piece/" + "0" * 32 + "/movie/9/http/host/x", 403), ("/nothing", 404)):
            self.assertEqual(self.get(path, self.port)[0], code, path)
        self.assertEqual(self.get(f"/watch/{self.WATCH}", self.port, "HEAD")[0], 200)
        self.assertFalse(self.tuners() or self.provider.asked)

    def test_logins_stay_out_of_the_log(self):
        self.get("/movie/someone/secretword/12.mp4")
        self.get("/someone/secretword/12", self.port)
        self.get("/player_api.php?username=someone&password=secretword")
        time.sleep(1)
        self.assertNotIn("secretword", "".join(p.read_text(errors="replace") for p in self.dir.glob("log*")))


class XtreamSource(Base, unittest.TestCase):
    NEWS, SPORT, MOVIE, WATCH = "71", "xc-5", "9", "xc-71"

    @classmethod
    def source(cls):
        return dict(live_source="xtream", xtream_server=cls.provider.here, xtream_username="me", xtream_password="word", epg_source="xtream")

    def test_logo_with_the_user_name_in_a_word(self):
        self.assertIn('tvg-logo="http://logos/me-tv.png"', self.get("/playlist.m3u")[1].decode())


class M3USource(Base, unittest.TestCase):
    NEWS, SPORT, MOVIE, WATCH = "71", "9", "9", "news"

    @classmethod
    def source(cls):
        return dict(live_source="m3u", m3u_path=cls.provider.here + "/list.m3u", epg_source="xmltv", xmltv_path=cls.provider.here + "/xmltv.php")

    def test_movie_in_the_playlist_goes_around_the_engine(self):
        self.assertRegex(self.get("/playlist.m3u")[1].decode(), r",The Film\nhttp://[^/]+/movie/xcstream/xcstream/9\.mp4\n")


class Terminal(unittest.TestCase):
    """The pages for VOD and catch-up."""

    def test_columns_fill_the_width_and_titles_get_the_room(self):
        import xcstream_main as m
        row = dict(tid="T1", since=time.monotonic(), kind="movie", title="A long title " * 9, show="The Show", channel="News", aired="Wed Dec 30, 18:30",
                   player="192.168.100.200", part=0.5, speed=1e6)
        for page in ("VOD", "CATCH-UP"):
            for columns in (80, 100, 140, 220):
                lines = m._terminal_page_lines([row], page, columns, 5)
                self.assertEqual(len(lines), 9)   # as high as the page of live, so nothing below it jumps
                for line in (*lines[:4], lines[-1]):
                    self.assertEqual(m._terminal_width(line), columns - 2, (page, columns, line))
                self.assertIn("192.168.100.200", lines[3])
                self.assertIn("50%", lines[3])
        self.assertIn("No movie", m._terminal_page_lines([], "VOD", 100, 5)[3])

    def test_counts_are_on_every_page(self):
        import xcstream_main as m
        for page in ("LIVE", "VOD", "CATCH-UP"):
            text = m.strip_ansi(m._terminal_tabs({"LIVE": 2, "VOD": 1}, page))
            self.assertEqual(text.split(), "L Live 2 V VOD 1 C Catch-up 0".split())

    @unittest.skipIf(os.name == "nt", "needs a pseudo-terminal")
    def test_keys(self):
        import pty
        from xcstream.terminal import TerminalProtection
        master, slave = pty.openpty()
        with os.fdopen(slave, "r") as stream:
            t = TerminalProtection(stream)
            t.enable()
            self.assertTrue(t.read_keys())
            self.assertEqual(t.key(0.05), "")
            os.write(master, b"v")
            self.assertEqual(t.key(1), "v")   # without Enter
            t.restore()
            os.write(master, b"v")
            self.assertEqual(t.key(0.1), "")   # lines again, as it was before
        os.close(master)


class SmallFixes(unittest.TestCase):
    def test_m3u_quotes_and_commas(self):
        import xcstream_main as m
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.m3u"
            path.write_text("#EXTM3U\n#EXTINF:-1 tvg-id='a,b' tvg-name=\"Bob's\" group-title='Films, \"Best\"',Bob's, the Show\nhttp://h/1\n"
                            "#EXTINF:-1,Plain, with \"quotes, too\"\nhttp://h/2\n")
            first, second = m.load_m3u(str(path)).values()
        self.assertEqual((first["tvg_id"], first["raw_attrs"]["tvg-name"], first["name"]), ("a,b", "Bob's", "Bob's, the Show"))
        self.assertNotIn('"', first["group"])
        self.assertEqual(second["name"], 'Plain, with "quotes, too"')

    def test_direct_names_in_any_language(self):
        from email.message import Message
        from xcstream.direct import source_from_headers
        for name in ("Café Télé", "日本のテレビ", "Plain"):
            h = Message()
            h["XCstream-Source"] = "http://h/1.ts"
            h["XCstream-Name"] = name.encode().decode("latin-1")   # as http.server reads it
            self.assertEqual(source_from_headers(h).name, name)

    def test_settings_from_the_environment(self):
        import xcstream_main as m
        from unittest.mock import patch
        with patch.dict(os.environ, XC_HDHOMERUN_ENABLED="true", XC_UPSTREAM_USER_AGENT="Agent", XC_XMLTV_PATH="/guide.xml", XC_EPG_POLL_INTERVAL="900"):
            c = m.Config.load("/nothing/here.json")
        self.assertEqual((c.hdhomerun_enabled, c.upstream_user_agent, c.xmltv_path, c.epg_poll_interval), (True, "Agent", "/guide.xml", 900))
        self.assertEqual(c.epg_parse_deadline, 300)

    def test_ffmpeg_of_another_xcstream_is_left_alone(self):
        import xcstream_main as m
        from types import SimpleNamespace
        def process(parent):
            return SimpleNamespace(parent=lambda: parent)
        def parent(pid, *command):
            return SimpleNamespace(pid=pid, cmdline=lambda: list(command))
        self.assertTrue(m._has_other_owner(process(parent(9, "/data/XCstream-0.10.0-linux-amd64", "--config", "x"))))
        self.assertTrue(m._has_other_owner(process(parent(9, "python3", "/app/xcstream_main.py"))))
        for p in (None, parent(1, "/sbin/init"), parent(1, "/bin/bash", "/usr/local/bin/xc-entrypoint"), parent(os.getpid(), "xcstream_main.py")):
            self.assertFalse(m._has_other_owner(process(p)))

    def test_a_guide_is_not_downloaded_every_two_minutes(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from xcstream import input_sources as inputs
        cfg = SimpleNamespace(m3u_path="", xmltv_path="http://h/guide.xml", epg_source="xmltv", epg_poll_interval=120)
        with tempfile.TemporaryDirectory() as d, patch.object(inputs, "download", return_value=b"<tv/>") as fetch:
            ask = lambda: inputs.resolve_input(cfg, "xml", d, lambda path: "guide", reuse_validated=True)
            for _ in range(3):
                ask()
            self.assertEqual(fetch.call_count, 1)
            cfg.epg_poll_interval = 300   # set by the user, so it counts
            ask()
            self.assertEqual(fetch.call_count, 2)


class Joined(unittest.TestCase):
    """players.py with a lineup, without the program."""

    def players(self, folder, **cfg):
        from types import SimpleNamespace
        from xcstream.players import Players
        self.asked = []
        cfg = SimpleNamespace(**{**dict(live_source="m3u", m3u_path="http://h/list.m3u", xmltv_path="", epg_source="none", xtream_epg_enabled=False, standard_m3u_enabled=True,
                                        upstream_user_agent="", available_tuners=2), **cfg})
        return Players(cfg, folder, "http://e", take=lambda n: 1, give=lambda t: None, rename=lambda t, n: None, free=lambda: True, guide=bytes,
                       rewrite=lambda: self.asked.append("rewrite"))

    def read(self, players, folder, text):
        import xcstream_main as m
        path = Path(folder) / "list.m3u"
        path.write_text("#EXTM3U\n" + text)
        lineup = m.load_m3u(str(path))
        players.refresh(path, lineup)
        return lineup

    def test_an_id_that_moves_to_another_channel_is_not_shared(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            p, h = self.players(d), SimpleNamespace(command="GET", client_address=("10.0.0.1", 1))
            p.shared.watch = lambda h, address: self.asked.append(address)
            self.read(p, d, "#EXTINF:-1,A\nhttp://h/live/me/word/71.ts\n")
            p.watch(h, p.numbers["71"])
            self.read(p, d, "#EXTINF:-1,New\nhttp://h/live/me/word/88.ts\n#EXTINF:-1,A\nhttp://h/live/me/word/71.ts\n")
            self.assertEqual((p.numbers["88"], p.numbers["71"]), ("1", "2"))
            p.watch(h, "1")
            self.assertNotEqual(*self.asked)
            self.assertEqual(self.asked[0].partition("?")[2], p.streams["2"])   # A is the same stream still

    def test_one_address_twice_and_a_bad_line(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.players(d)
            lineup = self.read(p, d, "".join(f"#EXTINF:-1 group-title=\"{g}\",{n}\n{u}\n" for g, n, u in (
                ("One", "A", "http://h/live/me/word/40.ts"), ("Two", "A again", "http://h/live/me/word/40.ts"), ("One", "Bad", "http://[SERVER]/live/x/y/5.ts"))))
            self.assertEqual({p.numbers[str(r["stream_id"])] for r in p.source.lists["get_live_streams"]}, {"1"})
            self.assertEqual(len(p.source.lists["get_live_streams"]), 2)
            for channel, entry in lineup.items():
                p.entry(channel, entry, entry["raw_attrs"])
            p = self.players(d, m3u_path="http://h/get.php?username=me&password=word")   # taken as a login
            self.read(p, d, "#EXTINF:-1,Bad\nhttp://[SERVER]/live/x/y/5.ts\n#EXTINF:-1,A\nhttp://h/me/word/40\n")
            self.assertEqual(p.numbers, {"40": "2"})

    def test_login_of_an_m3u_stays_out_of_pieces(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.players(d)
            self.read(p, d, "#EXTINF:-1,Film\nhttp://h/movie/me/w%40rd/12.mp4\n")
            for there in ("http://h/movie/me/w%40rd/seg1.ts", "http://cdn/x/me/w@rd/2.ts?u=me&p=w%40rd"):
                hidden = p.source.hide(there)
                self.assertNotRegex(hidden, "w(@|%40)rd|/me/|=me")
                self.assertEqual(p.source.show(hidden).replace("@", "%40"), there.replace("@", "%40"))

    def test_silent_provider_does_not_hold_up_the_start(self):
        from unittest.mock import patch
        from xcstream import players as module
        with tempfile.TemporaryDirectory() as d:
            p = self.players(d, live_source="xtream", xtream_server="http://h", xtream_username="me", xtream_password="word")
            go = threading.Event()
            with patch.object(module.Xtream, "ask", lambda *a: go.wait(20) and [{"category_id": 5, "category_name": "News"}]):
                began = time.time()
                p.refresh(None, {"xc-1": {"url": "http://h/live/me/word/1.ts"}})
                self.assertLess(time.time() - began, 7)
                self.assertEqual(p.groups, {})
                go.set()
                p.learning.join(5)
            self.assertEqual((p.groups, self.asked), ({"5": "News"}, ["rewrite"]))

    def test_login_in_a_logo(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from xcstream import input_sources as inputs
        for user, word, logo, kept in (("me", "word", "http://l/me-tv.png", True), ("me", "word", "http://l/x?u=me", False), ("me@mail.com", "p@ss", "http://l/i?u=me@mail.com&p=p%40ss", False)):
            cfg = SimpleNamespace(xtream_server="http://h", xtream_username=user, xtream_password=word)
            with patch.object(inputs, "download", return_value=json.dumps([{"stream_id": 1, "name": "A", "stream_icon": logo}]).encode()):
                self.assertEqual(logo in inputs.live_playlist(cfg).decode(), kept, logo)


if __name__ == "__main__":
    unittest.main()
