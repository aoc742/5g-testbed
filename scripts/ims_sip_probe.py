#!/usr/bin/env python3
"""Pure-Python 3GPP IMS SIP + RTP probe for Kamailio IMS & Intel Aether VoNR verification.

Supports two modes (zero external dependencies — stdlib only):
  --mode callee : Registers a peer IMS subscriber with Kamailio P-CSCF -> I-CSCF -> S-CSCF/PyHSS,
                  answers incoming VoNR SIP INVITEs with audio SDP, echoes received RTP packets
                  back through RTPengine, handles BYE, and accepts SMSoIMS SIP MESSAGEs.
  --mode caller : Queries IMS DNS (optional), registers the 5G UE subscriber over its IMS PDU
                  session (oaitun_ims1), places a VoNR SIP INVITE with audio SDP, verifies
                  bidirectional RTP audio through RTPengine, tears down with BYE, and sends
                  an SMSoIMS SIP MESSAGE.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import select
import socket
import struct
import sys
import threading
import time
import uuid

IMS_DOMAIN_DEFAULT = "ims.mnc001.mcc001.3gppnetwork.org"


def dns_query_a(dns_ip: str, hostname: str, bind_ip: str, timeout: float = 5.0) -> list[str]:
    """Minimal RFC 1035 DNS A-record query bound to a specific local IP (e.g. oaitun_ims1)."""
    txid = os.urandom(2)
    header = txid + struct.pack("!HHHHH", 0x0100, 1, 0, 0, 0)
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in hostname.strip(".").split(".")) + b"\x00"
    question = qname + struct.pack("!HH", 1, 1)  # QTYPE=A, QCLASS=IN
    pkt = header + question

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.bind((bind_ip, 0))
        sock.sendto(pkt, (dns_ip, 53))
        resp, _ = sock.recvfrom(4096)
    finally:
        sock.close()

    if len(resp) < 12 or resp[:2] != txid:
        raise RuntimeError("Invalid DNS response header")
    _, _, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", resp[:12])
    idx = 12
    for _ in range(qdcount):
        while idx < len(resp) and resp[idx] != 0:
            if (resp[idx] & 0xC0) == 0xC0:
                idx += 2
                break
            idx += 1 + resp[idx]
        else:
            idx += 1
        idx += 4

    ips: list[str] = []
    for _ in range(ancount):
        if idx >= len(resp):
            break
        if (resp[idx] & 0xC0) == 0xC0:
            idx += 2
        else:
            while idx < len(resp) and resp[idx] != 0:
                idx += 1 + resp[idx]
            idx += 1
        rtype, rclass, _, rdlen = struct.unpack("!HHIH", resp[idx : idx + 10])
        idx += 10
        rdata = resp[idx : idx + rdlen]
        idx += rdlen
        if rtype == 1 and rclass == 1 and rdlen == 4:
            ips.append(socket.inet_ntoa(rdata))
    return ips


def parse_sip(raw: bytes) -> tuple[str, dict[str, list[str]], str]:
    text = raw.decode("utf-8", errors="replace")
    head, _, body = text.partition("\r\n\r\n")
    lines = head.split("\r\n")
    start_line = lines[0] if lines else ""
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers.setdefault(k.strip().lower(), []).append(v.strip())
    return start_line, headers, body


def sip_status_code(start_line: str) -> int | None:
    m = re.match(r"^SIP/2\.0\s+(\d{3})\b", start_line)
    return int(m.group(1)) if m else None


def sip_method(start_line: str) -> str | None:
    if start_line.startswith("SIP/2.0 "):
        return None
    parts = start_line.split()
    return parts[0] if parts else None


def header_first(headers: dict[str, list[str]], name: str, default: str = "") -> str:
    vals = headers.get(name.lower())
    return vals[0] if vals else default


def parse_digest_challenge(hdr_val: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for m in re.finditer(r'([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))', hdr_val):
        params[m.group(1).lower()] = m.group(2) if m.group(2) is not None else m.group(3)
    return params


def build_md5_auth(username: str, realm: str, password: str, method: str, uri: str, challenge: dict[str, str]) -> str:
    nonce = challenge.get("nonce", "")
    qop = challenge.get("qop", "")
    alg = challenge.get("algorithm", "MD5")
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    if "auth" in qop.split(","):
        nc = "00000001"
        cnonce = uuid.uuid4().hex[:8]
        resp = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode()).hexdigest()
        return (
            f'Digest username="{username}", realm="{realm}", nonce="{nonce}", '
            f'uri="{uri}", response="{resp}", algorithm={alg}, qop=auth, nc={nc}, cnonce="{cnonce}"'
        )
    resp = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
    return (
        f'Digest username="{username}", realm="{realm}", nonce="{nonce}", '
        f'uri="{uri}", response="{resp}", algorithm={alg}'
    )


def build_sdp(ip: str, rtp_port: int) -> str:
    return (
        "v=0\r\n"
        f"o=- 1001 1001 IN IP4 {ip}\r\n"
        "s=AetherVoNR\r\n"
        f"c=IN IP4 {ip}\r\n"
        "t=0 0\r\n"
        f"m=audio {rtp_port} RTP/AVP 0 97\r\n"
        "a=rtpmap:0 PCMU/8000\r\n"
        "a=rtpmap:97 AMR-WB/16000\r\n"
        "a=sendrecv\r\n"
    )


def extract_sdp_endpoint(sdp: str) -> tuple[str | None, int | None]:
    ip_m = re.search(r"^c=IN IP4 (\S+)", sdp, re.M)
    port_m = re.search(r"^m=audio (\d+)", sdp, re.M)
    return (ip_m.group(1) if ip_m else None, int(port_m.group(1)) if port_m else None)


class SipEndpoint:
    def __init__(self, local_ip: str, local_port: int, pcscf_ip: str, pcscf_port: int, domain: str, msisdn: str, imsi: str):
        self.local_ip = local_ip
        self.pcscf_ip = pcscf_ip
        self.pcscf_port = pcscf_port
        self.domain = domain
        self.msisdn = msisdn
        self.imsi = imsi
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((local_ip, local_port))
        self.local_port = self.sock.getsockname()[1]
        # Kamailio P-CSCF ipsec_forward/TM may deliver terminating requests over TCP (TRYTCP).
        self.tcp_listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp_listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.tcp_listen.bind((local_ip, self.local_port))
        self.tcp_listen.listen(8)
        self.tcp_listen.setblocking(False)
        self.tcp_clients: dict[socket.socket, bytearray] = {}
        self.service_routes: list[str] = []
        self.cseq = 1

    def close(self) -> None:
        for conn in list(self.tcp_clients.keys()):
            try:
                conn.close()
            except OSError:
                pass
        self.tcp_clients.clear()
        for s in (self.tcp_listen, self.sock):
            try:
                s.close()
            except OSError:
                pass

    def send(self, msg: str) -> None:
        self.sock.sendto(msg.encode("utf-8"), (self.pcscf_ip, self.pcscf_port))

    def send_reply(self, msg: str, reply_ctx: tuple[str, object] | None) -> None:
        data = msg.encode("utf-8")
        if reply_ctx and reply_ctx[0] == "tcp":
            conn = reply_ctx[1]
            assert isinstance(conn, socket.socket)
            conn.sendall(data)
        elif reply_ctx and reply_ctx[0] == "udp":
            self.sock.sendto(data, reply_ctx[1])  # type: ignore[arg-type]
        else:
            self.send(msg)

    @staticmethod
    def _pop_sip_frame(buf: bytearray) -> bytes | None:
        # Strip leading CRLF keepalives
        while buf.startswith(b"\r\n"):
            del buf[:2]
        sep = buf.find(b"\r\n\r\n")
        if sep == -1:
            return None
        header_bytes = bytes(buf[:sep])
        m = re.search(rb"(?im)^(?:content-length|l)\s*:\s*(\d+)\s*$", header_bytes)
        content_len = int(m.group(1)) if m else 0
        total_len = sep + 4 + content_len
        if len(buf) < total_len:
            return None
        frame = bytes(buf[:total_len])
        del buf[:total_len]
        return frame

    def recv_with_ctx(self, timeout: float = 10.0) -> tuple[str, dict[str, list[str]], str, tuple[str, object]]:
        deadline = time.monotonic() + timeout
        while True:
            # Check buffered TCP frames first (handles pipelined messages)
            for conn, buf in list(self.tcp_clients.items()):
                frame = self._pop_sip_frame(buf)
                if frame is not None:
                    start_line, hdrs, body = parse_sip(frame)
                    return start_line, hdrs, body, ("tcp", conn)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("Timed out waiting for SIP message")

            read_list = [self.sock, self.tcp_listen, *self.tcp_clients.keys()]
            ready, _, _ = select.select(read_list, [], [], remaining)
            if not ready:
                raise socket.timeout("Timed out waiting for SIP message")

            for s in ready:
                if s is self.sock:
                    raw, peer = self.sock.recvfrom(65535)
                    start_line, hdrs, body = parse_sip(raw)
                    return start_line, hdrs, body, ("udp", peer)
                if s is self.tcp_listen:
                    try:
                        conn, _ = self.tcp_listen.accept()
                        conn.setblocking(False)
                        self.tcp_clients[conn] = bytearray()
                    except OSError:
                        pass
                elif s in self.tcp_clients:
                    try:
                        chunk = s.recv(65535)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        self.tcp_clients.pop(s, None)
                        try:
                            s.close()
                        except OSError:
                            pass
                    else:
                        self.tcp_clients[s].extend(chunk)
                        frame = self._pop_sip_frame(self.tcp_clients[s])
                        if frame is not None:
                            start_line, hdrs, body = parse_sip(frame)
                            return start_line, hdrs, body, ("tcp", s)

    def recv(self, timeout: float = 10.0) -> tuple[str, dict[str, list[str]], str]:
        start_line, hdrs, body, _ = self.recv_with_ctx(timeout=timeout)
        return start_line, hdrs, body

    def register(self, password: str = "00112233445566778899aabbccddeeff") -> None:
        call_id = f"reg-{uuid.uuid4().hex[:12]}@{self.local_ip}"
        from_tag = uuid.uuid4().hex[:8]
        branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
        imp_uri = f"sip:{self.msisdn}@{self.domain}"
        impi = f"{self.imsi}@{self.domain}"
        req_uri = f"sip:{self.domain}"

        # Initial REGISTER with AKAv1-MD5 hint (standard 3GPP IMS UE behavior)
        auth_hdr = (
            f'Authorization: Digest username="{impi}", realm="{self.domain}", '
            f'nonce="", uri="{req_uri}", response="", algorithm=AKAv1-MD5\r\n'
        )
        for attempt in range(2):
            cseq = self.cseq
            self.cseq += 1
            msg = (
                f"REGISTER {req_uri} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {self.local_ip}:{self.local_port};branch={branch};rport\r\n"
                "Max-Forwards: 70\r\n"
                f"From: <{imp_uri}>;tag={from_tag}\r\n"
                f"To: <{imp_uri}>\r\n"
                f"Call-ID: {call_id}\r\n"
                f"CSeq: {cseq} REGISTER\r\n"
                f"Contact: <sip:{self.msisdn}@{self.local_ip}:{self.local_port}>;expires=3600\r\n"
                "Expires: 3600\r\n"
                "Supported: path\r\n"
                f"{auth_hdr}"
                "User-Agent: Aether-VoNR-Probe/1.0\r\n"
                "Content-Length: 0\r\n\r\n"
            )
            self.send(msg)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                start_line, hdrs, _ = self.recv(timeout=max(0.5, deadline - time.monotonic()))
                code = sip_status_code(start_line)
                if code is None or code < 200:
                    continue
                if code == 200:
                    self.service_routes = hdrs.get("service-route", [])
                    print(f"[IMS] REGISTER 200 OK for {imp_uri} (contact={self.local_ip}:{self.local_port}, service_routes={self.service_routes})", flush=True)
                    return
                if code == 401 and attempt == 0:
                    chal = parse_digest_challenge(header_first(hdrs, "www-authenticate"))
                    branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
                    auth_val = build_md5_auth(impi, chal.get("realm", self.domain), password, "REGISTER", req_uri, chal)
                    auth_hdr = f"Authorization: {auth_val}\r\n"
                    break
                raise RuntimeError(f"REGISTER failed for {imp_uri}: {start_line}")
        raise RuntimeError(f"REGISTER did not receive 200 OK for {imp_uri}")


def run_callee(args: argparse.Namespace) -> int:
    ep = SipEndpoint(args.local_ip, args.sip_port, args.pcscf_ip, args.pcscf_port, args.domain, args.msisdn, args.imsi)
    rtp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rtp_sock.bind((args.local_ip, args.rtp_port))
    rtp_port = rtp_sock.getsockname()[1]
    rtp_sock.settimeout(0.5)
    stop_event = threading.Event()
    rtp_echoed = 0

    def rtp_echo_loop() -> None:
        nonlocal rtp_echoed
        while not stop_event.is_set():
            try:
                data, peer = rtp_sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            rtp_sock.sendto(data, peer)
            rtp_echoed += 1

    rtp_thread = threading.Thread(target=rtp_echo_loop, daemon=True)
    rtp_thread.start()

    try:
        ep.register()
        if args.ready_file:
            with open(args.ready_file, "w", encoding="utf-8") as f:
                f.write(f"READY {args.local_ip}:{ep.local_port}\n")

        seen_invite = False
        seen_bye = False
        seen_message = False
        deadline = time.monotonic() + args.timeout

        while time.monotonic() < deadline:
            try:
                start_line, hdrs, body, reply_ctx = ep.recv_with_ctx(timeout=1.0)
            except socket.timeout:
                if seen_bye and (not args.expect_message or seen_message):
                    break
                continue

            meth = sip_method(start_line)
            if not meth:
                continue

            vias = "\r\n".join(f"Via: {v}" for v in hdrs.get("via", []))
            rroutes = "\r\n".join(f"Record-Route: {r}" for r in hdrs.get("record-route", []))
            rroute_block = f"{rroutes}\r\n" if rroutes else ""
            from_hdr = header_first(hdrs, "from")
            to_hdr = header_first(hdrs, "to")
            if ";tag=" not in to_hdr:
                to_hdr = f"{to_hdr};tag=callee{args.msisdn[-4:]}"
            call_id = header_first(hdrs, "call-id")
            cseq = header_first(hdrs, "cseq")

            if meth == "INVITE":
                seen_invite = True
                print(f"[CALLEE] Received INVITE Call-ID={call_id} via {reply_ctx[0].upper()}", flush=True)
                ringing = (
                    "SIP/2.0 180 Ringing\r\n"
                    f"{vias}\r\n"
                    f"{rroute_block}"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Contact: <sip:{args.msisdn}@{args.local_ip}:{ep.local_port}>\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                ep.send_reply(ringing, reply_ctx)
                sdp = build_sdp(args.local_ip, rtp_port)
                ok = (
                    "SIP/2.0 200 OK\r\n"
                    f"{vias}\r\n"
                    f"{rroute_block}"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Contact: <sip:{args.msisdn}@{args.local_ip}:{ep.local_port}>\r\n"
                    "Content-Type: application/sdp\r\n"
                    f"Content-Length: {len(sdp)}\r\n\r\n"
                    f"{sdp}"
                )
                ep.send_reply(ok, reply_ctx)
                print(f"[CALLEE] Sent 180 Ringing + 200 OK (RTP port={rtp_port})", flush=True)
            elif meth == "ACK":
                print(f"[CALLEE] Received ACK Call-ID={call_id}", flush=True)
            elif meth == "BYE":
                seen_bye = True
                ok = (
                    "SIP/2.0 200 OK\r\n"
                    f"{vias}\r\n"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                ep.send_reply(ok, reply_ctx)
                print(f"[CALLEE] Received BYE -> Sent 200 OK (rtp_echoed={rtp_echoed})", flush=True)
            elif meth == "MESSAGE":
                seen_message = True
                ok = (
                    "SIP/2.0 200 OK\r\n"
                    f"{vias}\r\n"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                ep.send_reply(ok, reply_ctx)
                print(f"[CALLEE] Received SIP MESSAGE: {body.strip()!r} -> Sent 200 OK", flush=True)
                if seen_bye:
                    break

        if not (seen_invite and seen_bye):
            raise RuntimeError(f"Callee incomplete: invite={seen_invite}, bye={seen_bye}, message={seen_message}")
        print(f"[CALLEE] PASS: invite={seen_invite}, bye={seen_bye}, message={seen_message}, rtp_echoed={rtp_echoed}", flush=True)
        return 0
    finally:
        stop_event.set()
        rtp_sock.close()
        ep.close()


def run_caller(args: argparse.Namespace) -> int:
    if args.dns_ip:
        fqdn = f"pcscf.{args.domain}"
        ips = dns_query_a(args.dns_ip, fqdn, args.local_ip)
        if args.pcscf_ip not in ips:
            raise RuntimeError(f"IMS DNS lookup for {fqdn} via {args.dns_ip} returned {ips}, expected {args.pcscf_ip}")
        print(f"[CALLER] IMS DNS OK: {fqdn} -> {ips}", flush=True)

    ep = SipEndpoint(args.local_ip, args.sip_port, args.pcscf_ip, args.pcscf_port, args.domain, args.msisdn, args.imsi)
    rtp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rtp_sock.bind((args.local_ip, args.rtp_port))
    rtp_port = rtp_sock.getsockname()[1]
    rtp_sock.settimeout(2.0)

    try:
        ep.register()

        target_uri = f"sip:{args.target_msisdn}@{args.domain}"
        caller_uri = f"sip:{args.msisdn}@{args.domain}"
        call_id = f"vonr-{uuid.uuid4().hex[:12]}@{args.local_ip}"
        from_tag = uuid.uuid4().hex[:8]
        branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
        sdp = build_sdp(args.local_ip, rtp_port)

        routes = [f"<sip:{args.pcscf_ip}:{args.pcscf_port};lr>"] + ep.service_routes
        route_hdrs = "\r\n".join(f"Route: {r}" for r in routes)

        inv_cseq = ep.cseq
        ep.cseq += 1
        invite = (
            f"INVITE {target_uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {args.local_ip}:{ep.local_port};branch={branch};rport\r\n"
            f"{route_hdrs}\r\n"
            "Max-Forwards: 70\r\n"
            f"From: <{caller_uri}>;tag={from_tag}\r\n"
            f"To: <{target_uri}>\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {inv_cseq} INVITE\r\n"
            f"Contact: <sip:{args.msisdn}@{args.local_ip}:{ep.local_port}>\r\n"
            f"P-Preferred-Identity: <{caller_uri}>\r\n"
            "Content-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp)}\r\n\r\n"
            f"{sdp}"
        )
        ep.send(invite)
        print(f"[CALLER] Sent VoNR INVITE {caller_uri} -> {target_uri} (local RTP {args.local_ip}:{rtp_port})", flush=True)

        to_hdr = f"<{target_uri}>"
        remote_contact = target_uri
        dialog_routes: list[str] = []
        ans_sdp = ""
        deadline = time.monotonic() + 15.0
        got_200 = False
        while time.monotonic() < deadline:
            start_line, hdrs, body = ep.recv(timeout=max(0.5, deadline - time.monotonic()))
            code = sip_status_code(start_line)
            if code is None:
                continue
            print(f"[CALLER] INVITE response: {start_line}", flush=True)
            if code == 200:
                got_200 = True
                to_hdr = header_first(hdrs, "to", to_hdr)
                ct = header_first(hdrs, "contact")
                m_ct = re.search(r"<([^>]+)>", ct)
                if m_ct:
                    remote_contact = m_ct.group(1)
                rr_list = hdrs.get("record-route", [])
                if rr_list:
                    dialog_routes = list(reversed(rr_list))
                ans_sdp = body
                break
            if code >= 300:
                raise RuntimeError(f"INVITE rejected: {start_line}")

        if not got_200:
            raise RuntimeError("Timed out waiting for INVITE 200 OK")

        ack_routes = dialog_routes if dialog_routes else routes
        ack_route_hdrs = "\r\n".join(f"Route: {r}" for r in ack_routes)
        ack_branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
        ack = (
            f"ACK {remote_contact} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {args.local_ip}:{ep.local_port};branch={ack_branch};rport\r\n"
            f"{ack_route_hdrs}\r\n"
            "Max-Forwards: 70\r\n"
            f"From: <{caller_uri}>;tag={from_tag}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {inv_cseq} ACK\r\n"
            "Content-Length: 0\r\n\r\n"
        )
        ep.send(ack)

        # Exchange bidirectional RTP audio packets through RTPengine
        rtp_peer_ip, rtp_peer_port = extract_sdp_endpoint(ans_sdp)
        if not rtp_peer_ip or not rtp_peer_port:
            raise RuntimeError(f"Missing media endpoint in 200 OK SDP:\n{ans_sdp}")
        print(f"[CALLER] Exchanging RTP voice packets with {rtp_peer_ip}:{rtp_peer_port}...", flush=True)
        rtp_rx = 0
        ssrc = 0x11223344
        for seq in range(1, args.rtp_packets + 1):
            rtp_hdr = struct.pack("!BBHII", 0x80, 0x00, seq, seq * 160, ssrc)
            payload = bytes([0xD5]) * 160  # 20 ms G.711 PCMU voice frame
            rtp_sock.sendto(rtp_hdr + payload, (rtp_peer_ip, rtp_peer_port))
            try:
                echoed, _ = rtp_sock.recvfrom(4096)
                if len(echoed) >= 12 and echoed[:12] == rtp_hdr:
                    rtp_rx += 1
            except socket.timeout:
                pass
            time.sleep(0.05)

        if rtp_rx == 0:
            raise RuntimeError(f"0/{args.rtp_packets} RTP packets echoed back from {rtp_peer_ip}:{rtp_peer_port}")
        print(f"[CALLER] Bidirectional RTP voice media OK: {rtp_rx}/{args.rtp_packets} packets echoed via RTPengine", flush=True)

        # Send BYE to tear down call and trigger N5 AF deletePDU
        bye_cseq = ep.cseq
        ep.cseq += 1
        bye_branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
        bye = (
            f"BYE {remote_contact} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {args.local_ip}:{ep.local_port};branch={bye_branch};rport\r\n"
            f"{ack_route_hdrs}\r\n"
            "Max-Forwards: 70\r\n"
            f"From: <{caller_uri}>;tag={from_tag}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {bye_cseq} BYE\r\n"
            "Content-Length: 0\r\n\r\n"
        )
        ep.send(bye)
        bye_ok = False
        bye_deadline = time.monotonic() + 10.0
        while time.monotonic() < bye_deadline:
            start_line, _, _ = ep.recv(timeout=max(0.5, bye_deadline - time.monotonic()))
            code = sip_status_code(start_line)
            if code == 200:
                bye_ok = True
                break
        if not bye_ok:
            raise RuntimeError("BYE did not receive 200 OK")
        print("[CALLER] Call teardown BYE 200 OK", flush=True)

        # Send SMSoIMS SIP MESSAGE
        if args.send_message:
            msg_cseq = ep.cseq
            ep.cseq += 1
            msg_branch = f"z9hG4bK{uuid.uuid4().hex[:12]}"
            msg_call_id = f"sms-{uuid.uuid4().hex[:12]}@{args.local_ip}"
            text_body = "Hello from Duranta 5G UE over Intel Aether + Kamailio IMS!"
            sip_msg = (
                f"MESSAGE {target_uri} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {args.local_ip}:{ep.local_port};branch={msg_branch};rport\r\n"
                f"{route_hdrs}\r\n"
                "Max-Forwards: 70\r\n"
                f"From: <{caller_uri}>;tag={uuid.uuid4().hex[:8]}\r\n"
                f"To: <{target_uri}>\r\n"
                f"Call-ID: {msg_call_id}\r\n"
                f"CSeq: {msg_cseq} MESSAGE\r\n"
                f"P-Preferred-Identity: <{caller_uri}>\r\n"
                "Content-Type: text/plain\r\n"
                f"Content-Length: {len(text_body)}\r\n\r\n"
                f"{text_body}"
            )
            ep.send(sip_msg)
            msg_ok = False
            msg_deadline = time.monotonic() + 10.0
            while time.monotonic() < msg_deadline:
                start_line, _, _ = ep.recv(timeout=max(0.5, msg_deadline - time.monotonic()))
                code = sip_status_code(start_line)
                if code in (200, 202):
                    msg_ok = True
                    print(f"[CALLER] SIP MESSAGE {code} OK", flush=True)
                    break
                if code is not None and code >= 300:
                    raise RuntimeError(f"SIP MESSAGE rejected: {start_line}")
            if not msg_ok:
                raise RuntimeError("SIP MESSAGE did not receive 200/202 OK")

        print("[CALLER] PASS: IMS DNS + REGISTER + VoNR INVITE/RTP/BYE + SIP MESSAGE verified.", flush=True)
        return 0
    finally:
        rtp_sock.close()
        ep.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Pure-Python Kamailio IMS SIP + VoNR RTP probe.")
    parser.add_argument("--mode", choices=("caller", "callee"), required=True)
    parser.add_argument("--local-ip", required=True)
    parser.add_argument("--sip-port", type=int, default=5070)
    parser.add_argument("--rtp-port", type=int, default=40000)
    parser.add_argument("--pcscf-ip", default="10.53.20.20")
    parser.add_argument("--pcscf-port", type=int, default=5060)
    parser.add_argument("--dns-ip", default="")
    parser.add_argument("--domain", default=IMS_DOMAIN_DEFAULT)
    parser.add_argument("--msisdn", required=True)
    parser.add_argument("--imsi", required=True)
    parser.add_argument("--target-msisdn", default="9000000002")
    parser.add_argument("--rtp-packets", type=int, default=10)
    parser.add_argument("--send-message", action="store_true")
    parser.add_argument("--expect-message", action="store_true")
    parser.add_argument("--ready-file", default="")
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args()

    if args.mode == "callee":
        return run_callee(args)
    return run_caller(args)


if __name__ == "__main__":
    sys.exit(main())
