"""players: what XCstream offers to players besides the playlist of live channels.

    /player_api.php, /panel_api.php      signing in with Xtream, and all lists
    /get.php, /xmltv.php                 the same playlist and guide, where Xtream players look for them
    /movie/, /series/, /timeshift/       movies, episodes and catch-up, straight from the provider
    /piece/                              the pieces of those that are HLS
    /live/, /USER/PASS/ID, /watch/       live, from the engine. Everyone on a channel shares one tuner

A movie, an episode or a catch-up show takes one of the tuners while it plays, with the status PASS.
It has no engine: no FFmpeg, no ring, no recovery. The rules are in tunercount.py, and the video is
in passthrough.py. Lists come from catalog.py.

The channels keep the IDs XCstream gives them. Players that sign in ask by the number in the provider's
address, so refresh() notes which channel each number is.

Any user name and password sign in, as anyone who reaches the port can also read the playlist."""
from collections import deque
import hashlib
from pathlib import Path
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit
from weakref import WeakValueDictionary

from xcstream.catalog import M3U, MEDIA, Xtream, clean, ending, login_in, open_source
from xcstream.input_sources import has_guide, live_source
from xcstream.passthrough import kind_of, live_channel, open_piece, pass_through, piece_address, what_is
from xcstream.sharedlive import SharedLive
from xcstream.tunercount import PIECES, NoTuner, TunerCount

LOGIN = "/live/xcstream/xcstream/"          # players make the address of catch-up from this one
API = "/player_api.php", "/panel_api.php"
OF_CATCHUP = {"catchup", "catchup-type", "catchup-days", "catchup-source", "timeshift", "tvg-rec"}


def private(path):
    """Whether an address can have a login in it, so that the log leaves it out."""
    path = path.split("?", 1)[0]
    return path in (*API, "/get.php", "/xmltv.php") or path.startswith(("/piece/", "/live/", "/movie/", "/series/", "/timeshift/", "/streaming/")) or kind_of(path) is not None


def path_of(url):
    try:
        return urlsplit(url).path
    except ValueError:   # one bad line of a playlist
        return ""


class Playing:
    """What one player has of a movie, an episode or a catch-up show, for the pages of the terminal."""
    WINDOW = 5   # seconds the speed is taken over

    def __init__(self, player, kind, item):
        self.player, self.kind, self.item, self.title, self.show, self.channel, self.aired = player, kind, item, item, "", "", ""
        self.at = self.size = self.sent = 0   # bytes
        self.lock, self.times = threading.Lock(), deque()

    @property
    def page(self):
        return "CATCH-UP" if self.kind == "catch-up" else "VOD"

    def named(self, title):
        self.title = str(title)
        self.show, self.channel, self.aired = (getattr(title, k, "") for k in ("show", "channel", "aired"))

    def header(self, name, value):
        """Where in the file an answer begins, and how large the file is."""
        if name == "Content-Range":
            span, _, size = value.removeprefix("bytes ").partition("/")
            begin = span.partition("-")[0]
            if begin.isdigit() and size.isdigit():
                self.at, self.size = int(begin), int(size)
        elif name == "Content-Length" and value.isdigit() and not self.size:
            self.at, self.size = 0, int(value)

    def wrote(self, n):
        now = time.monotonic()
        with self.lock:
            self.at += n
            self.sent += n
            if not self.times or now - self.times[-1][0] > 0.25:
                self.times.append((now, self.sent - n))
            while self.times and now - self.times[0][0] > self.WINDOW:
                self.times.popleft()

    def speed(self):
        """Bytes a second."""
        now = time.monotonic()
        with self.lock:
            old = next(((t, n) for t, n in self.times if now - t <= self.WINDOW), None)
            return (self.sent - old[1]) / max(1, now - old[0]) if old else 0

    def part(self):
        """0 to 1, by the place in the file. None when it is not known, as with HLS."""
        return min(1, self.at / self.size) if self.size else None


class Name(str):
    """The name of a row. `playing` is what its page shows."""
    playing = None


class Meter:
    """A player's connection that notes what goes out."""

    def __init__(self, file, playing):
        self.file, self.playing = file, playing

    def write(self, data):
        n = self.file.write(data)
        self.playing.wrote(len(data))
        return n

    def __getattr__(self, name):
        return getattr(self.file, name)


class Players:
    """One for the program. `take`, `give` and `rename` are those of TunerCount, `free()` says whether a
    tuner is, `guide()` returns the published XMLTV, `rewrite()` writes the playlist again, and `engine` is the address of the stream port."""

    def __init__(self, cfg, folder, engine, *, take, give, rename, free, guide, rewrite=lambda: None, log=lambda message: None):
        self.cfg, self.folder, self.engine, self.free, self.guide, self.rewrite, self.log = cfg, Path(folder), engine, free, guide, rewrite, log
        self.count, self.shared = TunerCount(take, give, rename), SharedLive()
        self.source, self.numbers, self.places = None, {}, {}   # number -> channel, address -> number
        self.streams, self.learning = {}, None   # channel -> what is on it, whatever its ID is now
        self.playing = WeakValueDictionary()   # each is kept by the tuner that has it
        self.groups = {}   # of an Xtream login: number -> name. By number, players would sort them and lose the provider's order

    # ---------------------------------------------------------------- the source
    def refresh(self, path, lineup):
        """Before a new lineup is used. `path` is the file it came from, so nothing is fetched twice."""
        try:
            self.source = self.opened(path) or self.source
        except Exception as exc:   # what was read before stays, and live does not need it
            self.log(f"Movies and catch-up not available: {type(exc).__name__}")
        source, places, numbers, streams, channels = self.source, {}, {}, {}, {}
        items = source.items if isinstance(source, M3U) else {}
        for n, e in items.items():
            places.setdefault(e["url"], n)   # one address can be there twice, in two groups
        self.places = places
        for channel, entry in lineup.items():
            number = self.number(channel, entry["url"])
            channels.setdefault(entry["url"], channel)
            streams[channel] = hashlib.sha256((number or entry["url"]).encode("utf-8", "replace")).hexdigest()[:16]
            if number:
                numbers.setdefault(number, channel)
        for n, e in items.items():
            if e["kind"] == "live" and e["url"] in channels:
                numbers.setdefault(str(n), channels[e["url"]])
        self.numbers, self.streams = numbers, streams
        if live_source(self.cfg) == "xtream" and source and lineup:
            self.learn_groups()

    def learn_groups(self):
        """The names of the groups, beside everything else: a provider that is silent must not hold up the start."""
        if self.learning and self.learning.is_alive():
            return
        late = threading.Event()

        def learn():
            while True:
                try:
                    self.groups = {str(c.get("category_id")): clean(c.get("category_name") or "") for c in self.source.ask("get_live_categories")}
                    break
                except Exception as exc:   # numbered groups are better than none
                    self.log(f"Names of groups not available yet: {type(exc).__name__}")
                    late.set()
                    time.sleep(60)
            if late.is_set():
                self.rewrite()
        self.learning = threading.Thread(target=learn, daemon=True, name="groups")
        self.learning.start()
        self.learning.join(5)   # as a rule they are there for the first playlist
        if self.learning.is_alive():
            late.set()

    def opened(self, path):
        cfg, kind = self.cfg, live_source(self.cfg)
        if kind == "none":
            return None
        of = cfg.xtream_server if kind == "xtream" else cfg.m3u_path
        file = str(self.folder / f"players-{hashlib.sha256(of.encode()).hexdigest()[:16]}.json")
        source = self.source
        if source is None:
            source = Xtream(cfg.xtream_server, cfg.xtream_username, cfg.xtream_password, file) if kind == "xtream" else None
            if source is None:
                source = open_source(cfg.m3u_path, file) if login_in(cfg.m3u_path) else M3U(cfg.m3u_path, file)
        if isinstance(source, M3U):
            if path is None:
                return None
            source.path = str(path)
            source.load()
        if has_guide(cfg):
            source.own_guide = str(self.folder / "XCstream.xml")
        return source

    def number(self, channel, url):
        """The number players ask for this channel by, or None."""
        if isinstance(self.source, M3U):
            n = self.places.get(url)
            return str(n) if n else None
        if channel.startswith("xc-"):
            return channel[3:] if channel[3:].isdecimal() else None
        m = MEDIA.match(path_of(url))
        return m[4] if m and m[1] in (None, "live") else None

    def entry(self, channel, entry, attributes):
        """(attributes, path) of a channel in the playlist. What can be watched later gets an address that
        players can make catch-up from, and movies and episodes do not go through the live engine."""
        watch = f"/watch/{quote(str(channel), safe='')}"
        attributes = {k: v for k, v in attributes.items() if k.lower() not in OF_CATCHUP}   # those lead past XCstream
        if self.groups.get(attributes.get("group-title")):
            attributes["group-title"] = self.groups[attributes["group-title"]]
        source, url = self.source, entry["url"]
        if source is None:
            return attributes, watch
        if isinstance(source, M3U):
            n = self.places.get(url)
            e = source.items.get(n)
            if not e:
                return attributes, watch
            if e["kind"] != "live":
                return attributes, f"/{e['kind']}/xcstream/xcstream/{n}.{ending(url)}"
            days = source.days(e)
        else:
            m = MEDIA.match(path_of(url))
            if m and m[1] in ("movie", "series"):
                return attributes, f"/{m[1]}/xcstream/xcstream/{m[4]}{m[5] or ''}"
            n = self.number(channel, url)
            days = M3U.days({**{k.lower(): v for k, v in entry.get("raw_attrs", {}).items()}, "url": url}) if n else 0
        if not days or self.numbers.get(str(n)) != channel:   # the second of two with one number has no catch-up of its own
            return attributes, watch
        return {**attributes, "catchup": "xc", "catchup-days": str(days)}, f"{LOGIN}{n}.ts"

    # ---------------------------------------------------------------- requests
    def handle(self, h, form=""):
        """Answers the request of the BaseHTTPRequestHandler `h` if it is one of those above, else returns
        False. Its own addresses have to be looked at first: /a/b/NUMBER is a channel here."""
        u = urlsplit(h.path)
        path, kind = u.path, kind_of(u.path)
        if not self.cfg.standard_m3u_enabled or not (kind or path in (*API, "/get.php", "/xmltv.php") or path.startswith("/piece/")):
            return False
        self.prepare(h)
        q = {k: v[0] for k, v in parse_qs(f"{u.query}&{form}", keep_blank_values=True).items()}
        try:
            if path == "/get.php":
                self.send(h, 200, self.playlist(h), "audio/x-mpegurl; charset=utf-8")
            elif path == "/xmltv.php":
                self.xmltv(h)
            elif kind == "live":
                channel = self.numbers.get(live_channel(path))
                self.watch(h, channel) if channel else self.send(h, 404)
            elif self.source is None:
                self.send(h, 503, more=[("Retry-After", "10")])   # not read yet, or the provider is away
            elif path in API:
                self.send(h, 200, self.source.answer(q, *self.at(h), h.headers.get("User-Agent"), self.cfg.available_tuners))
            elif path.startswith("/piece/"):
                found = open_piece(h.path)
                if found:
                    self.play(h, found[0], found[1], self.source.show(found[2]), PIECES)
                else:
                    self.send(h, 403)
            else:
                address = self.source.address(path, u.query)
                if address:
                    self.play(h, *what_is(path, q), address)
                else:
                    self.send(h, 404)
        except NoTuner as exc:
            self.send(h, 503, more=[("XCstream-Reason", exc.reason), ("Retry-After", "2")])
        except Exception as exc:
            if not h.begun:   # else a part went out, so it ends there
                code = getattr(exc, "code", None)
                self.send(h, code if type(code) is int and 400 <= code < 600 else 502)
        return True

    def prepare(self, h):
        h.begun, h.close_connection = False, True
        if h.client_address[0] in ("127.0.0.1", "::1") and h.headers.get("X-Forwarded-For"):   # a proxy on this computer
            h.client_address = h.headers["X-Forwarded-For"].split(",")[-1].strip(), h.client_address[1]
        h.protocol_version = "HTTP/1.1"   # parts of files need it. Each answer closes the connection
        sends = h.send_response

        def send_response(*a):
            h.begun = True
            sends(*a)
        h.send_response = send_response
        if self.cfg.upstream_user_agent:   # as for live
            del h.headers["User-Agent"]
            h.headers["User-Agent"] = self.cfg.upstream_user_agent

    @staticmethod
    def send(h, code, body=b"", kind="application/json; charset=utf-8", more=()):
        h.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("Connection", "close"), *more):
            h.send_header(k, v)
        h.end_headers()
        if h.command != "HEAD":
            for i in range(0, len(body), 65536):   # the time limit is for each write, and a slow TV needs minutes for a large list
                h.wfile.write(body[i:i + 65536])

    @staticmethod
    def at(h):
        """XCstream at the address the player used."""
        u = urlsplit("//" + (h.headers.get("Host") or ""))
        host = u.hostname or h.connection.getsockname()[0]
        return f"[{host}]" if ":" in host else host, u.port or (80 if u.hostname else h.server.server_address[1])

    def playlist(self, h):
        return (self.folder / "XCstream.m3u").read_bytes()

    def xmltv(self, h):
        guide = self.guide()
        if guide:
            self.send(h, 200, guide, "application/xml; charset=utf-8")
        elif not has_guide(self.cfg) and self.source and self.source.guide():   # none is set, so the provider's own
            pass_through(h, self.source.guide())
        else:
            self.send(h, 503 if has_guide(self.cfg) else 404)

    # ---------------------------------------------------------------- live
    def watch(self, h, channel):
        """The engine's stream of a channel, shared by everyone who watches it."""
        if h.command == "HEAD":   # no tuner for that, and no length: it has none
            h.send_response(200)
            for k, v in (("Content-Type", "video/mp2t"), ("Connection", "close")):
                h.send_header(k, v)
            return h.end_headers()
        # With what is on it: in some playlists the ID is only the place in the list, and becomes another channel's.
        address, player = f"{self.engine}/engine/{quote(channel, safe='')}?{self.streams.get(channel, '')}", h.client_address[0]
        until = time.monotonic() + 1
        while address not in self.shared.channels and not self.free():   # the movie it just left still has its tuner
            with self.count.lock:
                self.count.let_go(player)
                closing = any(k[0] == player for k in self.count.lines)
            if not closing or time.monotonic() > until:
                break
            time.sleep(0.05)
        self.shared.watch(h, address)

    @staticmethod
    def engine_channel(h, path):
        """The channel of a request of watch(), or None when it is not from this computer."""
        if h.client_address[0] not in ("127.0.0.1", "::1", h.connection.getsockname()[0]):
            return None
        if h.headers.get("XCstream-Player"):
            h.client_address = h.headers["XCstream-Player"], h.client_address[1]
        return path[len("/engine/"):]

    # ---------------------------------------------------------------- movies, episodes and catch-up
    def play(self, h, kind, item, address, stay=None):
        host, port = self.at(h)
        back = lambda there: piece_address(f"http://{host}:{port}", kind, item, self.source.hide(there))
        player = h.client_address[0]
        key = self.count.key(player, kind, item)
        playing = self.playing.get(key) or self.playing.setdefault(key, Playing(player, kind, item))
        playing.item = item   # a skip in catch-up is the same line with another time
        name = Name(self.name(kind, item))
        name.playing = playing
        if stay is None:   # a piece of HLS says nothing about the whole
            sends = h.send_header

            def send_header(k, v):
                playing.header(k, v)
                sends(k, v)
            h.send_header = send_header
        h.wfile = Meter(h.wfile, playing)
        with self.count.using(player, kind, item, name, *([stay] if stay else [])) as turn:
            threading.Thread(target=self.look_up, args=(kind, item), daemon=True, name="title").start()
            pass_through(h, address, back=back, turn=turn)

    @staticmethod
    def name(kind, item, title=""):
        return f"{kind.capitalize()}: {title or item}"

    def look_up(self, kind, item):
        try:
            title = self.source.title(kind, item)
        except Exception:   # only a name
            title = ""
        for playing in list(self.playing.values()) if title else ():
            if (playing.kind, playing.item) == (kind, item):
                playing.named(title)
        self.count.name(kind, item, self.name(kind, item, title))   # known or not, the row is announced now
