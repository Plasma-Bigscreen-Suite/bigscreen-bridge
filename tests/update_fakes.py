"""Stand-ins for manual-update tests: GitHub's release list on loopback, and systemctl."""

import http.server
import json
import threading

from bigscreen_bridge import update


def releases(*versions):
    return [
        {
            "tag_name": f"v{version}",
            "draft": False,
            "prerelease": "rc" in version,
            "html_url": f"https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v{version}",
            "assets": [],
        }
        for version in versions
    ]


class Server(http.server.ThreadingHTTPServer):
    """A release list on loopback that counts how often it is asked; the updater is pointed at it."""

    def __init__(self, monkeypatch, *versions):
        body, outer = json.dumps(releases(*versions)).encode(), self
        self.asked = 0

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()
        monkeypatch.setattr(update, "RELEASES", f"http://127.0.0.1:{self.server_address[1]}/releases")

    def close(self):
        self.shutdown()
        self.server_close()


class Systemd:
    """`systemctl --user` as the bridge calls it: records each call; `active` is the unit's state."""

    def __init__(self, start_code=0):
        self.calls, self.active, self.start_code, self.on_start = [], False, start_code, None

    async def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "is-active":
            return (0, "activating") if self.active else (3, "inactive")
        if self.on_start:
            self.on_start()
        return self.start_code, ""
