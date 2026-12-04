#!/usr/bin/env python3
"""Run on the TV with the bridge venv: music pauses when a video starts. Never prints the token.

Needs a track loaded in Sendspin (play something to this TV from Music Assistant once).
The test plays this TV's music and a second player, then puts both back:

1. switch on: music playing, the other player starts -> the bridge pauses the music;
2. switch off: music playing, the other player resumes -> the music keeps playing;
3. the switch and the music are left as they were found, the other player stopped.

`--player youtube` (default) opens a YouTube video in VacuumTube through the bridge.
`--player vlc` plays a silent file in VLC: "any other app", and quiet at night.
"""

import argparse
import asyncio
import json
import tempfile
import time
import uuid
import wave
from pathlib import Path

import aiohttp
from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

MPRIS = "org.mpris.MediaPlayer2"
VIDEO = "M7lc1UVf-VE"  # YouTube's public embed test video


async def mpris(bus, prefix, member):
    """An MPRIS Play or Pause, e.g. on Sendspin's own player (it forwards to Music Assistant)."""
    names = await bus.call(
        Message(
            destination="org.freedesktop.DBus",
            path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus",
            member="ListNames",
        )
    )
    name = next((n for n in names.body[0] if n.startswith(MPRIS + "." + prefix)), None)
    assert name, f"no {prefix} MPRIS player on the session bus"
    reply = await bus.call(
        Message(destination=name, path="/org/mpris/MediaPlayer2", interface=MPRIS + ".Player", member=member)
    )
    assert reply.message_type != MessageType.ERROR, reply.error_name


def silence(seconds=600):
    """A silent WAV file for VLC to play."""
    path = Path(tempfile.mkdtemp()) / "silence.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 8000 * seconds)
    return path


async def main(player, video):
    config = json.loads((Path.home() / ".config/bigscreen-bridge/config.json").read_text())
    url = "http://127.0.0.1:" + str(config.get("port", 8765)) + "/ws"
    bus = await MessageBus().connect()
    async with (
        aiohttp.ClientSession() as session,
        session.ws_connect(url, headers={"Authorization": "Bearer " + config["token"]}) as ws,
    ):
        await ws.receive_json()

        async def command(name, **kwargs):
            request_id = str(uuid.uuid4())
            await ws.send_json({"id": request_id, "command": name, **kwargs})
            while True:
                message = await ws.receive_json(timeout=40)
                if message.get("id") == request_id:
                    return message

        async def state():
            reply = await command("get_state")
            assert reply["ok"], reply
            return reply["result"]

        def music(snapshot):
            return ((snapshot.get("sendspin") or {}).get("player") or {}).get("state")

        def other(snapshot):
            if player == "youtube":
                app = next(a for a in snapshot["apps"] if a["id"] == "vacuumtube")
                return (app.get("media") or {}).get("state")
            vlc = [p for p in snapshot.get("sessions", []) if "vlc" in str(p.get("name", "")).lower()]
            return vlc[0]["state"] if vlc else None

        async def other_command(member):
            if player == "youtube":
                return await command(member.lower(), app="vacuumtube")
            return await mpris(bus, "vlc", member)

        async def wait(predicate, what, seconds=25):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                snapshot = await state()
                if predicate(snapshot):
                    return snapshot
                await asyncio.sleep(0.5)
            seen = f"music={music(snapshot)} other={other(snapshot)}"
            raise AssertionError(f"timed out waiting for {what}: {seen}")

        initial = await state()
        sendspin_state = initial.get("sendspin") or {}
        assert isinstance(sendspin_state.get("auto_pause"), bool), "this bridge has no music auto-pause"
        switch, music_before, focused = sendspin_state["auto_pause"], music(initial), initial["active_app"]
        print("Sendspin:", sendspin_state.get("status"), "| music:", music_before, "| switch on:", switch)
        vlc = None

        async def music_playing():
            if music(await state()) != "playing":
                await mpris(bus, "Sendspin", "Play")
            await wait(lambda s: music(s) == "playing", "music to play (is a track loaded?)")

        try:
            # 1. Switch on: another player starting pauses the music.
            if other(initial) == "playing":
                await other_command("Pause")
                await wait(lambda s: other(s) != "playing", "the other player to pause")
            assert (await command("set_music_auto_pause", enabled=True))["ok"]
            await music_playing()
            if player == "youtube":
                opened = await command("open", app="vacuumtube", content_type="video", content_id=video)
                assert opened["ok"], opened
                if other(await state()) != "playing":
                    await other_command("Play")
            else:
                vlc = await asyncio.create_subprocess_exec(
                    "cvlc", "--quiet", "--control", "dbus", "--loop", str(silence()),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )  # fmt: skip
            snapshot = await wait(
                lambda s: other(s) == "playing" and music(s) in ("paused", "idle"), "the music to pause"
            )
            report = (await command("diagnostics"))["result"]["sendspin"]["last_auto_pause"]
            assert report and report["ok"], report
            print("PASS", report["app"], "started -> music paused:", music(snapshot), "| at", report["at"])

            # 2. Switch off: the other player resuming leaves the music playing.
            await other_command("Pause")
            await wait(lambda s: other(s) != "playing", "the other player to pause")
            assert (await command("set_music_auto_pause", enabled=False))["ok"]
            await music_playing()
            await other_command("Play")
            await wait(lambda s: other(s) == "playing", "the other player to play")
            await asyncio.sleep(5)
            assert music(await state()) == "playing", "the music was paused with the switch off"
            print("PASS switch off -> music kept playing")
        finally:
            if vlc:
                vlc.terminate()
                await vlc.wait()
            elif other(await state()) == "playing":
                await other_command("Pause")
            await command("set_music_auto_pause", enabled=switch)
            if music_before != "playing" and music(await state()) == "playing":
                await mpris(bus, "Sendspin", "Pause")
            if focused and focused != "vacuumtube":
                await command("focus", app=focused)
            bus.disconnect()
            print(
                "Restored: switch", "on" if switch else "off", "| other player stopped | music", music_before
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--player", choices=("youtube", "vlc"), default="youtube")
    parser.add_argument("--video", default=VIDEO, help="YouTube video ID to play")
    args = parser.parse_args()
    asyncio.run(main(args.player, args.video))
