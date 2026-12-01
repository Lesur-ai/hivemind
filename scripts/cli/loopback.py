"""One short-lived browser confirmation on this machine, using the stdlib only."""
import asyncio
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import re
import secrets
import threading
from urllib.parse import parse_qsl, urlsplit


class LoopbackReceiver:
    """No session credentials cross this listener; it receives a one-use proof."""
    def __init__(self):
        self.state = secrets.token_urlsafe(32)
        self.loop = asyncio.get_running_loop()
        self.proof = self.loop.create_future()
        self.claimed = False
        receiver = self

        class Server(HTTPServer):
            def get_request(self):
                connection, address = super().get_request()
                connection.settimeout(3)
                return connection, address

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # Neither the state nor proof may enter access logs.

            def do_GET(self):
                valid = False
                try:
                    parsed = urlsplit(self.path)
                    pairs = parse_qsl(parsed.query, strict_parsing=True, max_num_fields=3)
                    fields = dict(pairs)
                    valid = (len(self.path) <= 512 and parsed.path == '/callback' and not parsed.scheme and not parsed.netloc
                        and self.headers.get_all('Host') == [f'127.0.0.1:{receiver.port}']
                        and len(pairs) == len(fields) and set(fields) == {'state','proof'}
                        and hmac.compare_digest(fields['state'],receiver.state)
                        and re.fullmatch(r'[A-Za-z0-9_-]{43}', fields['proof']) is not None)
                except (ValueError, TypeError):
                    pass
                if not valid or receiver.claimed:
                    self.send_response(403);self.end_headers();return
                receiver.claimed = True
                def deliver():
                    if not receiver.proof.done(): receiver.proof.set_result(fields['proof'])
                receiver.loop.call_soon_threadsafe(deliver)
                content = b'Browser confirmation received. Return to your terminal to check the connection.'
                self.send_response(200)
                for key,value in (('Content-Type','text/plain; charset=utf-8'),('Content-Length',str(len(content))),
                        ('Cache-Control','no-store'),('Referrer-Policy','no-referrer'),
                        ('Content-Security-Policy',"default-src 'none'; frame-ancestors 'none'")):
                    self.send_header(key,value)
                self.end_headers();self.wfile.write(content)

        self.server = Server(('127.0.0.1',0),Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=lambda:self.server.serve_forever(poll_interval=.1),daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=4)
