"""Browser request boundary shared by the archive workbenches."""
from http.server import BaseHTTPRequestHandler
from ipaddress import IPv4Address


def validate_bind_host(host):
    try:
        return str(IPv4Address(host))
    except (ValueError, TypeError) as error:
        raise ValueError("bind host must be an IPv4 address") from error


class LocalRequestHandler(BaseHTTPRequestHandler):
    def _read_post_body(self, maximum: int) -> bytes:
        close_connection = self.close_connection
        self.close_connection = True
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get_all("Transfer-Encoding"):
            raise ValueError("request must provide one Content-Length")
        try:
            length = int(lengths[0])
        except ValueError as error:
            raise ValueError("request content length is invalid") from error
        if not 0 < length <= maximum:
            raise ValueError(f"request body must contain 1-{maximum} bytes")
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("request body is incomplete")
        self.close_connection = close_connection
        return body

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        port = self.server.server_port
        # The accepted socket identifies the destination interface even for 0.0.0.0.
        hosts = {"127.0.0.1", "localhost", self.connection.getsockname()[0]}
        authorities = {f"{host}:{port}" for host in hosts}
        if port == 80:
            authorities.update(hosts)
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        fetch_sites = self.headers.get_all("Sec-Fetch-Site", [])
        trusted_host = len(hosts) == 1 and hosts[0] in authorities
        authority = hosts[0] if trusted_host else ""
        if port == 80:
            authority = authority.removesuffix(":80")
        origin = f"http://{authority}"
        if (trusted_host
                and (not origins or origins == [origin])
                and all(value != "cross-site" for value in fetch_sites)):
            return True
        # Close before dispatch so an unread POST body cannot become a second request.
        self.close_connection = True
        body = b'{"error":{"code":"untrusted_request","message":"request must use the workbench origin"}}'
        self.send_response(403)
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        return False
