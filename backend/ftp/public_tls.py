"""Public explicit FTPS adapter preserving the StoreLimitless virtual filesystem."""

from OpenSSL import SSL
from pyftpdlib.handlers import FTPHandler, TLS_DTPHandler, TLS_FTPHandler

from .handler import StoreLimitlessDTPHandler, StoreLimitlessHandler
from .public_config import PublicFTPConfig


class FixedPassiveDTP(FTPHandler.passive_dtp):
    def bind(self, address):
        # pyftpdlib normally falls back to an ephemeral port when the fixed
        # range is exhausted. That port would not be reachable through NAT.
        if address[1] == 0:
            self.close()
            raise OSError("Public passive FTP port range exhausted")
        return super().bind(address)


class PublicDTP(TLS_DTPHandler, StoreLimitlessDTPHandler):
    def initiate_send(self):
        # The base producer may be started before the data TLS handshake.
        # Do not pause its socket or emit application data until TLS is ready.
        if self._ssl_accepting or self._ssl_closing:
            return
        return super().initiate_send()


class PublicHandler(TLS_FTPHandler, StoreLimitlessHandler):
    dtp_handler = PublicDTP
    passive_dtp = FixedPassiveDTP
    use_sendfile = False
    tls_control_required = True
    tls_data_required = True
    permit_foreign_addresses = False
    permit_privileged_ports = False

    def _make_epasv(self, extmode=False):
        try:
            return super()._make_epasv(extmode)
        except OSError:
            self.respond("425 No public passive data port available.")

    def ftp_PROT(self, line):
        if line.upper() == "C":
            self.respond("534 Public FTPS requires encrypted data connections.")
            return
        return super().ftp_PROT(line)

    def ftp_PORT(self, line):
        self.respond("502 Public FTPS requires passive mode.")

    def ftp_EPRT(self, line):
        self.respond("502 Public FTPS requires passive mode.")

    def ftp_ABOR(self, line):
        if self.data_channel is not None:
            # A TLS close_notify must not defer ABOR until after its reply.
            # Abort is intentionally an immediate, incomplete transfer.
            self.data_channel._error = True
        return super().ftp_ABOR(line)


def public_handler(config: PublicFTPConfig):
    class ConfiguredPublicHandler(PublicHandler):
        masquerade_address = config.public_ip
        passive_ports = config.passive_ports
        certfile = str(config.certfile)
        keyfile = str(config.keyfile)
        ssl_context = None
        ssl_options = (TLS_FTPHandler.ssl_options | SSL.OP_NO_TLSv1 | SSL.OP_NO_TLSv1_1)

    return ConfiguredPublicHandler
