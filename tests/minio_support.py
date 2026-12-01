"""Disposable, task-owned MinIO for the opt-in #1343 qualification.

Every container carries the `hivemind.task=issue-1343` label, is bound to
loopback, uses throw-away generated credentials passed through a private env file,
and is removed by name only: nothing it did not create is ever touched.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import time
import urllib.parse
from uuid import uuid4

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.credentials import Credentials
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

REPO = Path(__file__).resolve().parents[1]
LABEL = 'hivemind.task=issue-1343'
REGION = 'us-east-1'


# The exact release `minio-iam-fence-v1` was qualified against (#1343). It used
# to be read from the dev Compose service; Hivemind no longer bundles MinIO
# (#823), so this opt-in provider qualification pins it here. A bump still
# requires a new qualification.
QUALIFIED_IMAGE = ('minio/minio:RELEASE.2025-09-07T16-13-09Z'
                   '@sha256:14cea493d9a34af32f524e538b8346cf79f3321eff8e708c1e2960462bd8936e')


def pinned_image():
    """The qualified image, unless the operator explicitly overrides it."""
    return os.environ.get('HIVEMIND_MINIO_IMAGE') or QUALIFIED_IMAGE


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def docker_available():
    if shutil.which('docker') is None:
        return False
    return subprocess.run(['docker', 'info'], capture_output=True).returncode == 0


def encrypt_admin(secret, plaintext, *, ident=0):
    """Encode a MinIO admin request body (the format the server decodes)."""
    salt, nonce = os.urandom(32), os.urandom(8)
    key = Argon2id(salt=salt, length=32, iterations=1, lanes=4, memory_cost=64 * 1024).derive(secret.encode())
    aead = (AESGCM if ident == 0 else ChaCha20Poly1305)(key)
    mac = aead.encrypt(nonce + b'\0\0\0\0', b'', b'')
    size = 1 << 14
    chunks = [plaintext[i:i + size] for i in range(0, len(plaintext), size)] or [b'']
    blob = b''.join(aead.encrypt(nonce + (i + 1).to_bytes(4, 'little'), chunk,
                                 (b'\x80' if i == len(chunks) - 1 else b'\x00') + mac)
                    for i, chunk in enumerate(chunks))
    return salt + bytes([ident]) + nonce + blob


class Minio:
    """One labelled container. `start()` must be paired with `remove()`."""

    def __init__(self, tmp, image=None, name=None, env=None):
        self.extra_env = dict(env or {})
        self.image = image or pinned_image()
        self.name = name or f'hm1343-q-{uuid4().hex[:8]}'
        self.root_user = 'root' + secrets.token_hex(4)
        self.root_password = secrets.token_urlsafe(24)
        self.env_file = Path(tmp) / f'{self.name}.env'
        self.port = free_port()  # fixed across restarts, like a real endpoint
        self.volume = f'{self.name}-data'

    @property
    def endpoint(self):
        return f'http://127.0.0.1:{self.port}'

    def start(self):
        fd = os.open(self.env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(f'MINIO_ROOT_USER={self.root_user}\nMINIO_ROOT_PASSWORD={self.root_password}\n')
            stream.writelines(f'{key}={value}\n' for key, value in self.extra_env.items())
        subprocess.run(['docker', 'volume', 'create', '--label', LABEL, self.volume], check=True, capture_output=True)
        subprocess.run(['docker', 'run', '-d', '--name', self.name, '--label', LABEL, '-p', f'127.0.0.1:{self.port}:9000', '--add-host', 'host.docker.internal:host-gateway',
                        '--env-file', str(self.env_file), '-v', f'{self.volume}:/data', self.image,
                        'server', '/data', '--address', ':9000', '--console-address', ':9001'],
                       check=True, capture_output=True)
        self._wait()

    def _wait(self):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=2)
                connection.request('GET', '/minio/health/ready')
                if connection.getresponse().status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.3)
        raise RuntimeError('disposable MinIO did not become ready')

    def restart(self):
        subprocess.run(['docker', 'restart', self.name], check=True, capture_output=True)
        self._wait()

    def remove(self):
        subprocess.run(['docker', 'rm', '-f', self.name], capture_output=True)
        subprocess.run(['docker', 'volume', 'rm', '-f', self.volume], capture_output=True)
        self.env_file.unlink(missing_ok=True)

    # ----- control plane (root) --------------------------------------------------
    def admin(self, method, path, query=None, body=b'', creds=None):
        user, password = creds or (self.root_user, self.root_password)
        target = '/minio/admin/v3/' + path + ('?' + urllib.parse.urlencode(query, quote_via=urllib.parse.quote) if query else '')
        request = AWSRequest(method=method, url=self.endpoint + target, data=body,
                             headers={'x-amz-content-sha256': hashlib.sha256(body).hexdigest()})
        SigV4Auth(Credentials(user, password), 's3', REGION).add_auth(request)
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        connection.request(method, target, body=body or None, headers=dict(request.headers))
        response = connection.getresponse()
        return response.status, response.read()

    def admin_ok(self, *args, **kwargs):
        status, data = self.admin(*args, **kwargs)
        assert status == 200, (args[:2], status, data[:200])
        return data

    def add_user(self, access_key, secret, policy='readwrite'):
        self.admin_ok('PUT', 'add-user', {'accessKey': access_key},
                      encrypt_admin(self.root_password, json.dumps({'secretKey': secret, 'status': 'enabled'}).encode()))
        if policy:
            self.admin_ok('PUT', 'set-user-or-group-policy',
                          {'policyName': policy, 'userOrGroup': access_key, 'isGroup': 'false'})

    def remove_user(self, access_key):
        self.admin('DELETE', 'remove-user', {'accessKey': access_key})

    def add_service_account(self, parent, access_key, secret):
        body = json.dumps({'policy': None, 'targetUser': parent, 'accessKey': access_key, 'secretKey': secret,
                           'name': 'q', 'description': 'q', 'expiration': None, 'status': 'on'}).encode()
        self.admin_ok('PUT', 'add-service-account', body=encrypt_admin(self.root_password, body))

    def remove_service_account(self, access_key):
        self.admin('DELETE', 'delete-service-account', {'accessKey': access_key})

    def add_group(self, name, members):
        self.admin_ok('PUT', 'update-group-members',
                      body=json.dumps({'group': name, 'members': members, 'isRemove': False, 'groupStatus': 'enabled'}).encode())

    def remove_group(self, name):
        """A group must be emptied before it can be removed."""
        status, data = self.admin('GET', 'group', {'group': name})
        members = json.loads(data).get('members') or [] if status == 200 else []
        for isRemove, who in ((True, members), (True, [])):
            self.admin('PUT', 'update-group-members',
                       body=json.dumps({'group': name, 'members': who, 'isRemove': isRemove, 'groupStatus': 'enabled'}).encode())

    def deployment_id(self):
        return json.loads(self.admin_ok('GET', 'info'))['deploymentID']

    def user_info(self, access_key):
        return json.loads(self.admin_ok('GET', 'user-info', {'accessKey': access_key}))

    def user_status(self, access_key):
        return self.user_info(access_key)['status']

    def user_policy(self, access_key):
        return self.user_info(access_key).get('policyName', '')

    def set_policy(self, access_key, policies):
        """'' detaches. MinIO only edits an enabled user."""
        self.admin_ok('PUT', 'set-user-or-group-policy', {'policyName': policies, 'userOrGroup': access_key, 'isGroup': 'false'})

    def set_status(self, access_key, enabled):
        self.admin_ok('PUT', 'set-user-status', {'accessKey': access_key, 'status': 'enabled' if enabled else 'disabled'})

    # ----- data plane ------------------------------------------------------------
    def s3(self, access_key=None, secret=None, **extra):
        return boto3.client(
            's3', endpoint_url=self.endpoint, aws_access_key_id=access_key or self.root_user,
            aws_secret_access_key=secret or self.root_password, region_name=REGION,
            config=Config(signature_version='s3v4', s3={'addressing_style': 'path'},
                          retries={'max_attempts': 1, 'mode': 'standard'}, connect_timeout=5, read_timeout=60, **extra))

    def purge_bucket(self, bucket):
        client = self.s3()
        try:
            for page in client.get_paginator('list_objects_v2').paginate(Bucket=bucket):
                for row in page.get('Contents', ()):
                    client.delete_object(Bucket=bucket, Key=row['Key'])
            client.delete_bucket(Bucket=bucket)
        except Exception:
            pass


def trickled_put(client, bucket, key, *, seconds, step=0.25):
    """Start an authenticated PUT whose body arrives slowly; returns a handle with .join()."""
    import threading
    url = urllib.parse.urlparse(client.generate_presigned_url('put_object', Params={'Bucket': bucket, 'Key': key}, ExpiresIn=600))
    chunks = max(1, int(seconds / step))
    state = {'status': None, 'finished_at': None}

    def run():
        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=120)
        connection.putrequest('PUT', url.path + '?' + url.query)
        connection.putheader('Content-Length', str(chunks))
        connection.endheaders()
        for _ in range(chunks):
            connection.send(b'x')
            time.sleep(step)
        response = connection.getresponse()
        response.read()
        state['status'], state['finished_at'] = response.status, time.monotonic()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    state['thread'] = thread
    return state


class DelayedSelfUpdate:
    """An administrative request the application key authorised, whose body arrives later.

    MinIO authenticates and authorises `add-user` for the caller's own key before it reads the
    body, then applies the status in it. Started before a fence and completed after it, this is
    the "delayed accepted mutation" an S3 in-flight series cannot see.
    """

    def __init__(self, minio, access_key, secret, status='enabled'):
        body = encrypt_admin(secret, json.dumps({'secretKey': secret, 'status': status}).encode())
        query = urllib.parse.urlencode({'accessKey': access_key})
        path = '/minio/admin/v3/add-user'
        request = AWSRequest(method='PUT', url=f'{minio.endpoint}{path}?{query}', data=body,
                             headers={'x-amz-content-sha256': hashlib.sha256(body).hexdigest()})
        SigV4Auth(Credentials(access_key, secret), 's3', REGION).add_auth(request)
        self.body, self.connection = body, http.client.HTTPConnection('127.0.0.1', minio.port, timeout=60)
        self.connection.putrequest('PUT', f'{path}?{query}', skip_accept_encoding=True)
        for key, value in request.headers.items():
            self.connection.putheader(key, value)
        self.connection.putheader('Content-Length', str(len(body)))
        self.connection.endheaders()
        self.connection.send(body[:10])  # authorised, waiting for the rest

    def complete(self):
        self.connection.send(self.body[10:])
        response = self.connection.getresponse()
        response.read()
        return response.status
