#!/usr/bin/env python3
"""Runs rebecca-node in this container (XRAY_PANEL=rebecca, supervisord program "rebecca-node").

No panel runs here. The Rebecca panel is on another server (usually the Iran one) and connects
to this node on its port (62050 unless REBECCA_NODE_PORT says otherwise), through the BackPack
tunnel or directly. The node runs Xray with the inbounds and users that the panel sends.

Variables:
    REBECCA_NODE_BUNDLE  the "Node install bundle" the panel shows for this node, whole: its
                         CERTIFICATE and its PRIVATE KEY. It is saved in the volume, so removing
                         the variable later changes nothing; set it again when the panel gives a
                         new one.
    REBECCA_NODE_PORT    the port the panel connects to (what the Railway TCP Proxy points at, or
                         what the tunnel forwards to). Default: 62050.
    REBECCA_NODE_PUBLIC  true: no tunnel. The node's port accepts connections from outside (on
                         Railway through a TCP Proxy). The node only lets in a client holding the key
                         of its bundle (mutual TLS). Default: false, local connections only.
                         With a Railway TCP Proxy the log then says, a few seconds after the start,
                         whether the node can be reached through it (OK, or NOT REACHABLE and why).

Everything the node keeps is under /var/lib/rebecca-node, a link to /etc/x-ui/rebecca-node.
"""
import os
import re
import socket
import ssl
import sys
import time

DATA = "/var/lib/rebecca-node"
CERT = DATA + "/ssl_cert.pem"   # these two are also the node's default paths
KEY = DATA + "/ssl_key.pem"
SPOOL = DATA + "/usage-spool.json"   # usage not yet taken by the panel, and its numbering
NODE_BIN = "/opt/rebecca/node/rebecca-node"
NODE_VERSION_FILE = "/opt/rebecca/node/VERSION"
XRAY_DIR = "/opt/rebecca/xray"
DEFAULT_PORT = 62050   # the panel connects here, unless REBECCA_NODE_PORT says another
API_PORT = 62051       # Xray's API, used by the node itself
PAUSE = 60             # seconds before supervisord tries again after a problem with the variable

PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+?)-----(.*?)-----END \1-----", re.S)


def say(msg):
    print("[rebecca-node] " + msg, flush=True)


def give_up(msg):
    say(msg)
    time.sleep(PAUSE)
    sys.exit(1)


def pem(label, body):
    lines = "\n".join(body[i:i + 64] for i in range(0, len(body), 64))
    return "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (label, lines, label)


def split_bundle(text):
    """(certificate, private key) as clean PEM, whatever happened to the line breaks.

    A variable field may keep them, turn them into spaces or into a literal \\n, or drop them."""
    cert = key = None
    for label, body in PEM_BLOCK.findall(text.replace("\\r", "").replace("\\n", "\n")):
        body = "".join(body.split())
        if label == "CERTIFICATE" and cert is None:
            cert = pem(label, body)
        elif label.endswith("PRIVATE KEY") and key is None:
            key = pem(label, body)
    if cert is None or key is None:
        raise ValueError("it must hold both the CERTIFICATE and the PRIVATE KEY, each from its "
                         "-----BEGIN line to its -----END line")
    return cert, key


def write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def check_pair(cert_file, key_file):
    # Fails if either file is damaged or they do not belong together. The empty password keeps
    # an encrypted key from asking for one.
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert_file, key_file,
                                                            password=lambda: "")


def save_bundle(text):
    cert, key = split_bundle(text)
    write_private(CERT + ".new", cert)
    write_private(KEY + ".new", key)
    try:
        check_pair(CERT + ".new", KEY + ".new")
    except (ssl.SSLError, ValueError) as err:
        os.remove(CERT + ".new")
        os.remove(KEY + ".new")
        raise ValueError("the certificate or the key is damaged, or they are not a pair (%s)"
                         % err) from None
    os.replace(CERT + ".new", CERT)
    os.replace(KEY + ".new", KEY)


def seed_usage_numbers():
    """Makes a node that has no saved data number its usage reports from a value never used before.

    The node numbers them 1, 2, 3... and keeps the count in SPOOL. The panel remembers the numbers
    it has seen from this node and does not add the traffic of a repeated one, so a node that lost
    its data (no volume, or a new one) and began at 1 again would go uncounted. The time in
    milliseconds is above every earlier number. The node reads this JSON form of the file and then
    rewrites it in its own."""
    if os.path.isfile(SPOOL) and os.path.getsize(SPOOL) > 0:
        return
    write_private(SPOOL + ".new", '{"next_batch": %d}\n' % int(time.time() * 1000))
    os.replace(SPOOL + ".new", SPOOL)


def prepare():
    # DATA is a link into the volume, so create what it points to.
    target = os.path.realpath(DATA)
    os.makedirs(target, mode=0o700, exist_ok=True)
    os.chmod(target, 0o700)

    bundle = os.environ.get("REBECCA_NODE_BUNDLE", "").strip()
    if bundle:
        try:
            save_bundle(bundle)
        except ValueError as err:
            give_up("NOT STARTED: REBECCA_NODE_BUNDLE cannot be used: %s. Copy the whole "
                    "'Node install bundle' of this node from the Rebecca panel." % err)
        say("install bundle taken from REBECCA_NODE_BUNDLE")
    elif os.path.isfile(CERT) and os.path.isfile(KEY):
        say("REBECCA_NODE_BUNDLE is not set: using the bundle saved in the volume")
    else:
        give_up("NOT STARTED: REBECCA_NODE_BUNDLE is not set. In your Rebecca panel add a "
                "node, put its 'Node install bundle' in this variable and redeploy.")
    seed_usage_numbers()


def node_port():
    """The port of the node: REBECCA_NODE_PORT, or 62050 when it is empty or not set."""
    value = os.environ.get("REBECCA_NODE_PORT", "").strip().strip("\"'").strip()
    if not value:
        return DEFAULT_PORT
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        give_up("NOT STARTED: REBECCA_NODE_PORT is '%s'. It must be a number from 1 to 65535."
                % value)
    port = int(value)
    panel = os.environ.get("PANEL_PORT", "").strip().strip("\"'").strip()
    panel = int(panel) if re.fullmatch(r"[0-9]{1,5}", panel) else 7777
    taken = {API_PORT: "Xray's API, which the node uses itself",
             panel: "the BackPack web panel (PANEL_PORT)"}
    if port in taken:
        give_up("NOT STARTED: REBECCA_NODE_PORT is %d, but that port is used by %s. Pick another."
                % (port, taken[port]))
    return port


def wants_public():
    value = os.environ.get("REBECCA_NODE_PUBLIC", "").strip().strip("\"'").strip().lower()
    if value in ("", "0", "false", "no", "off"):
        return False
    if value in ("1", "true", "yes", "on"):
        return True
    give_up("NOT STARTED: REBECCA_NODE_PUBLIC must be true or false.")


def how_to_connect(public, port):
    # Railway sets these three when the service has a TCP Proxy.
    proxied, domain, outer = (os.environ.get("RAILWAY_TCP_" + name, "")
                              for name in ("APPLICATION_PORT", "PROXY_DOMAIN", "PROXY_PORT"))
    if not public:
        say("Forward port %d in the tunnel on the Iran server, and point the node in the panel "
            "at it." % port)
        if proxied == str(port):
            say("NOTE: a Railway TCP Proxy points at port %d, but the node accepts local "
                "connections only. To use the proxy, set REBECCA_NODE_PUBLIC=true." % port)
    elif proxied == str(port) and domain and outer:
        say("In your Rebecca panel give this node the address %s and the control port %s."
            % (domain, outer))
    else:
        if proxied and proxied != str(port):
            say("NOTE: the Railway TCP Proxy points at port %s, not %d. Set its port to %d, or "
                "REBECCA_NODE_PORT to %s." % (proxied, port, port, proxied))
        say("Make port %d reachable from the panel (Railway: Settings > Networking > TCP Proxy, "
            "port %d, then redeploy) and give the panel the address and port you get."
            % (port, port))


WATCH_FILE = "/run/rebecca-node-watch.pid"
WATCH_SECONDS = 240     # how long to try
WATCH_EVERY = 15


def answers_tls(host, port):
    """None if a TLS server answers at host:port (the node does, and then asks for a client
    certificate); otherwise why not."""
    try:
        raw = socket.create_connection((host, port), timeout=6)
    except OSError as err:
        return "cannot connect: %s" % (err.strerror or err)
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.wrap_socket(raw).close()
        return None
    except ssl.SSLEOFError:
        return "connected, but the connection was closed without a TLS answer"
    except ssl.SSLError as err:      # an alert from the other side: a TLS server did answer
        return None if "ALERT" in str(err).upper() else "TLS error: %s" % err
    except OSError as err:           # reset, timeout
        return "connected, but no TLS answer (%s)" % (err.strerror or err or "timeout")
    finally:
        raw.close()


def watch(port, domain, outer, proxied):
    """Say, in the log, whether the node can be reached through the Railway TCP Proxy. It runs
    beside the node for a few minutes, from inside the container."""
    me = str(os.getpid())
    with open(WATCH_FILE, "w") as f:
        f.write(me)
    address = "%s:%s" % (domain, outer)
    started = time.time()
    time.sleep(8)
    told = None
    while time.time() - started < WATCH_SECONDS:
        try:
            with open(WATCH_FILE) as f:
                if f.read().strip() != me:    # a newer start of the node has its own check
                    return
        except OSError:
            return
        local = answers_tls("127.0.0.1", port)
        if local is not None:
            # the node is not up yet (or it is not listening): not the proxy's doing
            if time.time() - started > 60 and told != "local":
                say("The node does not answer on port %d inside the container (%s)." % (port, local))
                told = "local"
        else:
            result = answers_tls(domain, int(outer))
            if result is None:
                say("OK: the node answers through the Railway TCP Proxy at %s. Give your Rebecca "
                    "panel this address and the control port %s." % (address, outer))
                return
            if told != result:
                told = result
                say("NOT REACHABLE through the Railway TCP Proxy %s (%s), although the node "
                    "answers on port %d inside the container. Check:" % (address, result, port))
                say("  - the TCP Proxy must point at port %d (Railway says: %s);"
                    % (port, proxied or "not set"))
                if os.environ.get("PORT") not in (None, "", str(port)):
                    say("  - the variable PORT is set to %s: Railway has been reported to send the "
                        "TCP Proxy to PORT when it is set; remove it or set it to %d;"
                        % (os.environ["PORT"], port))
                say("  - after changing the proxy, deploy again. This check runs inside the "
                    "container; if the panel connects, ignore it.")
        time.sleep(WATCH_EVERY)


def start_watch(port, domain, outer, proxied):
    """Starts watch() as a process of its own, which the node's exec does not replace."""
    child = os.fork()
    if child:
        os.waitpid(child, 0)
        return
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        devnull = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull, 0)
        watch(port, domain, outer, proxied)
    except BaseException:
        pass
    finally:
        os._exit(0)


def run():
    port = node_port()
    public = wants_public()
    host = "0.0.0.0" if public else "127.0.0.1"
    prepare()
    with open(NODE_VERSION_FILE) as f:
        version = f.read().strip()
    # A clean environment on purpose: a stray SSL_CERT_FILE or XRAY_* variable would change
    # which certificates and files the node and Xray use, and neither needs the private key
    # in its environment.
    env = {name: os.environ[name] for name in ("PATH", "HOME", "TZ") if name in os.environ}
    env.update(
        REBECCA_DATA_DIR=DATA,
        SERVICE_HOST=host,
        SERVICE_PORT=str(port),
        XRAY_API_HOST="127.0.0.1",
        XRAY_API_PORT=str(API_PORT),
        SSL_CLIENT_CERT_FILE=CERT,
        XRAY_EXECUTABLE_PATH=XRAY_DIR + "/xray",
        XRAY_ASSETS_PATH=XRAY_DIR,
        NODE_VERSION=version,
    )
    say("starting rebecca-node %s on %s:%d" % (version, host, port))
    how_to_connect(public, port)
    proxied, domain, outer = (os.environ.get("RAILWAY_TCP_" + name, "")
                              for name in ("APPLICATION_PORT", "PROXY_DOMAIN", "PROXY_PORT"))
    if public and domain and re.fullmatch(r"[0-9]{1,5}", outer):
        sys.stdout.flush()
        start_watch(port, domain, outer, proxied)
    os.execve(NODE_BIN, [NODE_BIN], env)


if __name__ == "__main__":
    try:
        run()
    except Exception as err:   # one readable line in the log instead of a traceback
        give_up("could not start: %s" % err)
