"""The real MQTT client the bridge builds, against a minimal MQTT 3.1.1 broker on loopback."""

import asyncio

from bigscreen_bridge.mqtt import connect


async def read_packet(reader):
    first = (await reader.readexactly(1))[0]
    length, shift = 0, 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            break
    return first, await reader.readexactly(length)


def strings(data, count):
    """`count` length-prefixed fields from the start of `data`, and the rest."""
    fields = []
    for _ in range(count):
        size = int.from_bytes(data[:2], "big")
        fields.append(data[2 : 2 + size])
        data = data[2 + size :]
    return fields, data


class Broker:
    """Accepts one session: records CONNECT's fields and every PUBLISH, acknowledges both."""

    def __init__(self):
        self.connect, self.published, self.disconnected = None, [], asyncio.Event()

    async def handle(self, reader, writer):
        try:
            while True:
                kind, body = await read_packet(reader)
                if kind >> 4 == 1:  # CONNECT
                    (protocol,), rest = strings(body, 1)
                    flags = rest[1]
                    fields, _ = strings(rest[4:], 1 + 2 * bool(flags & 0x04) + bool(flags & 0x80) + 1)
                    self.connect = {
                        "protocol": protocol,
                        "will_retain": bool(flags & 0x20),
                        "will_qos": (flags >> 3) & 3,
                        "will_topic": fields[1].decode(),
                        "will": fields[2].decode(),
                        "username": fields[3].decode(),
                        "password": fields[4].decode(),
                    }
                    writer.write(b"\x20\x02\x00\x00")
                elif kind >> 4 == 3:  # PUBLISH, QoS 1
                    (topic,), rest = strings(body, 1)
                    self.published.append((topic.decode(), rest[2:].decode(), bool(kind & 1)))
                    writer.write(b"\x40\x02" + rest[:2])
                elif kind >> 4 == 14:  # DISCONNECT
                    break
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            self.disconnected.set()
            writer.close()


async def test_the_client_announces_its_last_will_and_credentials():
    broker = Broker()
    server = await asyncio.start_server(broker.handle, "127.0.0.1", 0)
    options = {
        "host": "127.0.0.1",
        "port": server.sockets[0].getsockname()[1],
        "username": "tv",
        "password": "broker-secret",
        "tls": False,
        "base": "bigscreen/test-device",
    }
    try:
        async with connect(options) as client:
            await client.publish("bigscreen/test-device/availability", "online", qos=1, retain=True)
        await asyncio.wait_for(broker.disconnected.wait(), 5)
    finally:
        server.close()
        await server.wait_closed()
    assert broker.connect == {
        "protocol": b"MQTT",
        "will_retain": True,
        "will_qos": 1,
        "will_topic": "bigscreen/test-device/availability",
        "will": "offline",
        "username": "tv",
        "password": "broker-secret",
    }
    assert broker.published == [("bigscreen/test-device/availability", "online", True)]


async def test_tls_builds_a_verifying_context():
    client = connect(
        {
            "host": "broker.invalid",
            "port": 8883,
            "username": None,
            "password": None,
            "tls": True,
            "base": "b/d",
        }
    )
    context = client._client._ssl_context
    assert context is not None and context.check_hostname and context.verify_mode.name == "CERT_REQUIRED"
