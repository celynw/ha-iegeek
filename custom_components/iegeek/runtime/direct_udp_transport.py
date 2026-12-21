"""LAN-only UDP transport for the media loop and camera wake socket."""

import socket


class DirectUdpTransport:
    def __init__(self, *, bind_ip, camera_ip, bind_port=0, wake_port=16685):
        self.server_ip = bind_ip
        self.server_port = 0
        self.bind_ip = bind_ip
        self.bind_port = int(bind_port)
        if not 0 <= self.bind_port <= 65535:
            raise ValueError("bind_port must be 0..65535")
        self.wake_port = None if wake_port is None else int(wake_port)
        if self.wake_port is not None and not 0 <= self.wake_port <= 65535:
            raise ValueError("wake_port must be 0..65535")
        self.camera_ip = camera_ip
        self.sock = None
        self.wake_sock = None
        self.local_port = None
        self.relay_ip = None
        self.relay_port = None
        self.mapped_ip = None
        self.mapped_port = None

    def connect(self):
        try:
            if self.wake_port is not None:
                self.wake_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.wake_sock.settimeout(5.0)
                self.wake_sock.bind((self.bind_ip, self.wake_port))
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.settimeout(5.0)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024 * 1024)
            self.sock.bind((self.bind_ip, self.bind_port))
            self.local_port = self.sock.getsockname()[1]
        except OSError:
            self.close()
            raise

    def allocate(self):
        if self.sock is None:
            raise OSError("UDP socket is not connected")
        self.relay_ip = self.bind_ip
        self.relay_port = self.local_port
        return True

    def open_socket(self):
        if self.sock is None:
            raise OSError("UDP socket is closed")
        return self.sock

    def _send_camera(self, peer_ip, peer_port, data):
        if peer_ip != self.camera_ip:
            raise OSError("LAN-only transport rejected a non-camera destination")
        self.open_socket().sendto(data, (peer_ip, int(peer_port)))

    def send_direct(self, peer_ip, peer_port, data):
        self._send_camera(peer_ip, peer_port, data)

    def send_to_peer(self, peer_ip, peer_port, data):
        self._send_camera(peer_ip, peer_port, data)

    def send_ice_binding(self, peer_ip, peer_port, local_ufrag, remote_ufrag,
                         remote_pwd, use_candidate=True):
        from ._cloudplus.turn_client import build_ice_binding_request
        packet = build_ice_binding_request(
            local_ufrag=local_ufrag,
            remote_ufrag=remote_ufrag,
            remote_pwd=remote_pwd,
            use_candidate=use_candidate,
        )
        self._send_camera(peer_ip, peer_port, packet)

    def recv_data(self, timeout=5.0):
        sock = self.open_socket()
        sock.settimeout(timeout)
        try:
            while True:
                data, (peer_ip, peer_port) = sock.recvfrom(65536)
                if peer_ip == self.camera_ip:
                    return data, peer_ip, peer_port
        except socket.timeout:
            return None, None, None

    def create_permission(self, peer_ip):
        return peer_ip == self.camera_ip

    def channel_bind(self, peer_ip, peer_port):
        return peer_ip == self.camera_ip

    def refresh(self, lifetime=600):
        return True

    def close(self):
        sock = self.sock
        self.sock = None
        if sock is not None:
            sock.close()
        wake_sock = self.wake_sock
        self.wake_sock = None
        if wake_sock is not None:
            wake_sock.close()
