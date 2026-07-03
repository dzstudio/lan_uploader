import json
import os
import shutil
import socket
import struct
import time
import uuid
import webbrowser
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import unquote, urlparse, parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, 'uploads')
DATA_DIR = os.path.join(BASE_DIR, 'data')
STATE_FILE = os.path.join(DATA_DIR, 'state.json')
TEMPLATE_DIR = os.path.join(BASE_DIR, 'templates')

MAX_UPLOAD = 20 * 1024 * 1024 * 1024  # 20GB
CHUNK_SIZE = 10 * 1024 * 1024          # 10MB

# ---------------------------------------------------------------------------
# State management
# ---------------------------------------------------------------------------

state = {
    'settings': {'auto_approve': False, 'hostname': '文件投递站', 'upload_dir': '', 'port': 8878},
    'blocked_ips': [],
    'uploads': {},   # id -> {filename, saved_as, size, ip, time, status}
}


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
            defaults = state['settings'].copy()
            defaults.update(data.get('settings', {}))
            state['settings'] = defaults
            state['blocked_ips'] = data.get('blocked_ips', [])
            state['uploads'] = data.get('uploads', {})
    ud = state['settings'].get('upload_dir')
    if ud:
        os.makedirs(ud, exist_ok=True)


def save_state():
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _upload_dir():
    d = state['settings'].get('upload_dir') or UPLOAD_DIR
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Multipart parser (streaming, handles 20GB)
# ---------------------------------------------------------------------------

def parse_multipart(handler):
    ct = handler.headers.get('Content-Type', '')
    if 'boundary=' not in ct:
        return None, 'no_boundary'
    boundary = ct.split('boundary=')[-1].strip().encode()
    content_length = int(handler.headers.get('Content-Length', 0))
    if content_length > MAX_UPLOAD:
        return None, 'too_large'

    # Phase 1: read until header/body separator
    buf = b''
    while b'\r\n\r\n' not in buf:
        chunk = handler.rfile.read(min(4096, content_length - len(buf)))
        if not chunk:
            break
        buf += chunk

    hdr_end = buf.index(b'\r\n\r\n')
    header_block = buf[:hdr_end].decode('utf-8', errors='replace')
    body_buf = buf[hdr_end + 4:]

    original_name = None
    for line in header_block.split('\r\n'):
        if 'filename="' in line:
            original_name = line.split('filename="')[1].rsplit('"', 1)[0]
    if not original_name:
        return None, 'no_filename'

    # Preserve original filename with macOS-style duplicate handling
    upload_dir = _upload_dir()
    base, ext = os.path.splitext(original_name)
    saved_name = original_name
    save_path = os.path.join(upload_dir, saved_name)
    counter = 1
    while os.path.exists(save_path):
        saved_name = f'{base} ({counter}){ext}'
        save_path = os.path.join(upload_dir, saved_name)
        counter += 1
    boundary_marker = b'--' + boundary
    file_size = 0

    # Check disk space
    try:
        usage = shutil.disk_usage(upload_dir)
        if usage.free < content_length + 1024 * 1024:
            return None, 'disk_full'
    except OSError:
        pass

    # Phase 2: stream to disk
    marker = b'\r\n' + boundary_marker
    try:
        with open(save_path, 'wb') as out:
            total_read = len(buf)
            tail = b''
            while True:
                search_buf = tail + body_buf
                pos = search_buf.find(marker)
                if pos != -1:
                    if pos > 0:
                        out.write(search_buf[:pos])
                        file_size += pos
                    break
                flush_limit = max(0, len(search_buf) - (len(marker) + 2))
                if flush_limit > 0:
                    out.write(search_buf[:flush_limit])
                    file_size += flush_limit
                    tail = search_buf[flush_limit:]
                else:
                    tail = search_buf
                remaining = content_length - total_read
                if remaining <= 0:
                    out.write(tail)
                    file_size += len(tail)
                    break
                chunk = handler.rfile.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    out.write(tail)
                    file_size += len(tail)
                    break
                total_read += len(chunk)
                body_buf = chunk
    except OSError:
        if os.path.exists(save_path):
            os.remove(save_path)
        return None, 'write_error'

    return {'original_name': original_name, 'saved_as': saved_name,
            'size': file_size, 'path': save_path}, None


def parse_multipart_with_fields(handler):
    """Parse multipart form data returning (fields_dict, file_result, error).
    fields_dict contains non-file form fields (e.g. pre_id).
    file_result is {original_name, saved_as, size, path} on success.
    """
    ct = handler.headers.get('Content-Type', '')
    if 'boundary=' not in ct:
        return None, None, 'no_boundary'
    boundary = ct.split('boundary=')[-1].strip().encode()
    content_length = int(handler.headers.get('Content-Length', 0))
    if content_length > MAX_UPLOAD:
        return None, None, 'too_large'

    buf = b''
    while b'\r\n\r\n' not in buf:
        chunk = handler.rfile.read(min(4096, content_length - len(buf)))
        if not chunk:
            break
        buf += chunk

    hdr_end = buf.index(b'\r\n\r\n')
    preamble = buf[:hdr_end].decode('utf-8', errors='replace')
    body_buf = buf[hdr_end + 4:]

    fields = {}
    original_name = None
    for line in preamble.split('\r\n'):
        if 'name="' in line and 'filename="' not in line:
            try:
                n = line.split('name="')[1].split('"')[0]
                v = line.split('name="')[1].split('"')[1].strip().lstrip(':').strip().strip('"')
                fields[n] = v
            except Exception:
                pass
        if 'filename="' in line:
            original_name = line.split('filename="')[1].rsplit('"', 1)[0]

    if not original_name:
        return fields, None, 'no_filename'

    upload_dir = _upload_dir()
    base, ext = os.path.splitext(original_name)
    saved_name = original_name
    save_path = os.path.join(upload_dir, saved_name)
    counter = 1
    while os.path.exists(save_path):
        saved_name = f'{base} ({counter}){ext}'
        save_path = os.path.join(upload_dir, saved_name)
        counter += 1
    boundary_marker = b'--' + boundary
    file_size = 0

    try:
        usage = shutil.disk_usage(upload_dir)
        if usage.free < content_length + 1024 * 1024:
            return fields, None, 'disk_full'
    except OSError:
        pass

    marker = b'\r\n' + boundary_marker
    try:
        with open(save_path, 'wb') as out:
            total_read = len(buf)
            tail = b''
            while True:
                search_buf = tail + body_buf
                pos = search_buf.find(marker)
                if pos != -1:
                    if pos > 0:
                        out.write(search_buf[:pos])
                        file_size += pos
                    break
                flush_limit = max(0, len(search_buf) - (len(marker) + 2))
                if flush_limit > 0:
                    out.write(search_buf[:flush_limit])
                    file_size += flush_limit
                    tail = search_buf[flush_limit:]
                else:
                    tail = search_buf
                remaining = content_length - total_read
                if remaining <= 0:
                    out.write(tail)
                    file_size += len(tail)
                    break
                chunk = handler.rfile.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    out.write(tail)
                    file_size += len(tail)
                    break
                total_read += len(chunk)
                body_buf = chunk
    except OSError:
        if os.path.exists(save_path):
            os.remove(save_path)
        return fields, None, 'write_error'

    return fields, {'original_name': original_name, 'saved_as': saved_name,
                     'size': file_size, 'path': save_path}, None


def get_qr_image_url(text):
    try:
        import qrcode
        import io
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=8, border=0)
        qr.add_data(text)
        qr.make(fit=True)
        matrix = qr.get_matrix()
        n = len(matrix)
        size = n * 8
        rects = []
        for r in range(n):
            for c in range(n):
                if matrix[r][c]:
                    rects.append(f'<rect x="{c*8}" y="{r*8}" width="8" height="8"/>')
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}"><rect width="{size}" height="{size}" fill="#fff"/>{"".join(rects)}</svg>'
        return 'data:image/svg+xml;base64,' + __import__('base64').b64encode(svg.encode()).decode()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------

def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'


def get_wifi_name():
    import subprocess, platform, plistlib, re
    try:
        if platform.system() == 'Darwin':
            # Parse CachedScanRecord from scutil to extract SSID
            # macOS redacts SSID in most tools, but the binary plist in
            # CachedScanRecord still contains readable network names
            try:
                out = subprocess.check_output(
                    ['scutil'],
                    input=b'show State:/Network/Interface/en0/AirPort\n',
                    timeout=5, stderr=subprocess.DEVNULL
                ).decode()
                hex_data = ''
                in_record = False
                for line in out.split('\n'):
                    if 'CachedScanRecord' in line:
                        in_record = True
                        m = re.search(r'0x([0-9a-fA-F]+)', line)
                        if m:
                            hex_data = m.group(1)
                        continue
                    if in_record:
                        stripped = line.strip()
                        if stripped.startswith('0x'):
                            m = re.search(r'0x([0-9a-fA-F]+)', stripped)
                            if m:
                                hex_data += m.group(1)
                        elif stripped and not stripped[0].isalpha():
                            clean = stripped.replace(' ', '')
                            if clean and all(c in '0123456789abcdefABCDEF' for c in clean[:20]):
                                hex_data += clean
                        else:
                            break
                if hex_data:
                    raw = bytes.fromhex(hex_data)
                    data = plistlib.loads(raw)
                    objects = data.get('$objects', [])
                    # Find SSID_STR key, then follow UID reference to its value
                    ssid_str_idx = None
                    for i, obj in enumerate(objects):
                        if obj == 'SSID_STR':
                            ssid_str_idx = i
                            break
                    if ssid_str_idx is not None:
                        # Search dicts for NS.keys containing SSID_STR index
                        for obj in objects:
                            if isinstance(obj, dict):
                                ns_keys = obj.get('NS.keys', [])
                                ns_objects = obj.get('NS.objects', [])
                                if ns_keys and ns_objects:
                                    for ki, ko in zip(ns_keys, ns_objects):
                                        ki_val = ki.data if hasattr(ki, 'data') else ki
                                        ko_val = ko.data if hasattr(ko, 'data') else ko
                                        if ki_val == ssid_str_idx and isinstance(ko_val, int):
                                            val = objects[ko_val]
                                            if isinstance(val, str) and val:
                                                return val
            except Exception:
                pass

            # Fallback: networksetup
            for iface in ('en0', 'en1'):
                try:
                    out = subprocess.check_output(
                        ['networksetup', '-getairportnetwork', iface],
                        timeout=2, stderr=subprocess.DEVNULL
                    ).decode()
                    if 'associated with' in out:
                        return out.split('associated with')[1].strip()
                except Exception:
                    pass
        elif platform.system() == 'Linux':
            out = subprocess.check_output(
                ['iwgetid', '-r'], timeout=2, stderr=subprocess.DEVNULL
            ).decode().strip()
            if out:
                return out
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):

    def _json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _html(self, code, body):
        try:
            self.send_response(code)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_error(self, code, message=None, explain=None):
        try:
            super().send_error(code, message=message, explain=explain)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _client_ip(self):
        fwd = self.headers.get('X-Forwarded-For', '')
        if fwd:
            return fwd.split(',')[0].strip()
        return self.client_address[0]

    def _path(self):
        return urlparse(self.path).path

    def _params(self):
        return parse_qs(urlparse(self.path).query)

    # --- GET routes ---

    def do_GET(self):
        path = self._path()
        params = self._params()

        if path in ('/favicon.ico', '/favicon.svg'):
            fav = os.path.join(BASE_DIR, 'static', 'favicon.svg')
            if os.path.exists(fav):
                with open(fav, 'rb') as f:
                    data = f.read()
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/svg+xml')
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('Cache-Control', 'public, max-age=86400')
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                self.send_error(404)
            return

        if path == '/':
            tpl = os.path.join(TEMPLATE_DIR, 'admin.html')
            with open(tpl, 'rb') as f:
                html = f.read().decode()
            local_ip = get_local_ip()
            port = state['settings'].get('port', 8878)
            client_url = f'http://{local_ip}:{port}/c'
            qr_url = get_qr_image_url(client_url)
            html = html.replace('{{CLIENT_URL}}', client_url)
            html = html.replace('{{QR_URL}}', qr_url or '')
            self._html(200, html.encode())
            return

        if path == '/c':
            tpl = os.path.join(TEMPLATE_DIR, 'upload.html')
            with open(tpl, 'rb') as f:
                html = f.read().decode()
            hostname = state['settings'].get('hostname', '文件投递站')
            html = html.replace('{{HOSTNAME}}', hostname)
            self._html(200, html.encode())
            return

        if path == '/api/pending':
            items = [dict(id=k, **v) for k, v in state['uploads'].items()
                     if v['status'] == 'pending']
            items.sort(key=lambda x: x['time'], reverse=True)
            self._json(200, items)
            return

        if path == '/api/uploads':
            filt = params.get('status', [None])[0]
            items = []
            for k, v in state['uploads'].items():
                if filt and v['status'] != filt:
                    continue
                items.append(dict(id=k, **v))
            items.sort(key=lambda x: x['time'], reverse=True)
            self._json(200, items)
            return

        if path == '/api/settings':
            self._json(200, state['settings'])
            return

        if path == '/api/blocked':
            self._json(200, state['blocked_ips'])
            return

        if path == '/api/client_ip':
            self._json(200, {'ip': self._client_ip()})
            return

        if path == '/api/wifi':
            self._json(200, {'ssid': get_wifi_name()})
            return

        if path == '/api/browse_dirs':
            req_path = params.get('path', [''])[0]
            if not req_path:
                req_path = _upload_dir()
            req_path = os.path.normpath(req_path)
            parent = os.path.dirname(req_path)
            if parent == req_path:
                parent = None
            dirs = []
            try:
                for entry in sorted(os.listdir(req_path)):
                    if entry.startswith('.'):
                        continue
                    full = os.path.join(req_path, entry)
                    if os.path.isdir(full):
                        try:
                            os.listdir(full)
                            dirs.append({'name': entry, 'path': full})
                        except OSError:
                            pass
            except OSError:
                pass
            self._json(200, {'path': req_path, 'parent': parent, 'dirs': dirs})
            return

        self.send_error(404)

    # --- POST routes ---

    def do_POST(self):
        path = self._path()

        if path == '/upload':
            ip = self._client_ip()
            if ip in state['blocked_ips']:
                self._json(200, {'success': False, 'message': '你的IP已被禁止上传',
                                 'blocked': True})
                return

            fields, result, err = parse_multipart_with_fields(self)
            err_map = {'too_large': '文件过大', 'no_filename': '文件名为空',
                       'disk_full': '磁盘空间不足', 'write_error': '文件写入失败'}
            if err:
                msg = err_map.get(err, '上传失败')
                self._json(400, {'success': False, 'message': msg})
                return

            pre_id = fields.get('pre_id', '')
            if pre_id:
                rec = state['uploads'].get(pre_id)
                if not rec or rec.get('status') != 'pre_approved':
                    self._json(400, {'success': False, 'message': '大文件审核未通过'})
                    return
                rec['filename'] = result['original_name']
                rec['saved_as'] = result['saved_as']
                rec['size'] = result['size']
                rec['ip'] = ip
                rec['time'] = time.time()
                rec['status'] = 'pending' if not state['settings']['auto_approve'] else 'approved'
                save_state()
                self._json(200, {
                    'success': True,
                    'message': '上传成功' if rec['status'] == 'approved' else '文件已提交，等待管理员审核',
                    'id': pre_id, 'status': rec['status'],
                })
                return

            upload_id = uuid.uuid4().hex[:12]
            now = time.time()
            if state['settings']['auto_approve']:
                status = 'approved'
                msg = '上传成功'
            else:
                status = 'pending'
                msg = '文件已提交，等待管理员审核'

            state['uploads'][upload_id] = {
                'filename': result['original_name'],
                'saved_as': result['saved_as'],
                'size': result['size'],
                'ip': ip,
                'time': now,
                'status': status,
            }
            save_state()

            self._json(200, {
                'success': True, 'message': msg,
                'id': upload_id, 'status': status,
            })
            return

        if path == '/api/unblock':
            body = self._read_body()
            ip = body.get('ip')
            if ip in state['blocked_ips']:
                state['blocked_ips'].remove(ip)
                save_state()
            self._json(200, {'ok': True})
            return

        if path == '/api/settings':
            body = self._read_body()
            changed = False
            restart_port = None
            if 'auto_approve' in body:
                state['settings']['auto_approve'] = bool(body['auto_approve'])
                changed = True
            if 'hostname' in body:
                h = str(body['hostname']).strip()
                if h:
                    state['settings']['hostname'] = h
                    changed = True
            if 'upload_dir' in body:
                d = str(body['upload_dir']).strip()
                if d:
                    try:
                        os.makedirs(d, exist_ok=True)
                        test_file = os.path.join(d, '.write_test')
                        with open(test_file, 'w') as f:
                            f.write('')
                        os.remove(test_file)
                        state['settings']['upload_dir'] = d
                        changed = True
                    except OSError as e:
                        self._json(400, {'ok': False, 'message': f'目录不可用: {e}'})
                        return
                else:
                    state['settings']['upload_dir'] = ''
                    changed = True
            if 'port' in body:
                try:
                    p = int(body['port'])
                    if 1024 <= p <= 65535:
                        state['settings']['port'] = p
                        changed = True
                        restart_port = p
                    else:
                        self._json(400, {'ok': False, 'message': '端口范围: 1024-65535'})
                        return
                except (ValueError, TypeError):
                    self._json(400, {'ok': False, 'message': '端口格式错误'})
                    return
            if changed:
                save_state()
            resp = dict(state['settings'])
            if restart_port is not None:
                resp['_restart_port'] = restart_port
                import threading
                def _restart():
                    import subprocess, sys, time as _t
                    _t.sleep(1)
                    subprocess.Popen([sys.executable, __file__, '--port', str(restart_port)],
                                     start_new_session=True)
                    _t.sleep(0.5)
                    os._exit(0)
                threading.Thread(target=_restart, daemon=True).start()
            self._json(200, resp)
            return

        if path == '/api/open_directory':
            import subprocess, platform
            d = _upload_dir()
            try:
                if platform.system() == 'Darwin':
                    subprocess.Popen(['open', d])
                elif platform.system() == 'Windows':
                    subprocess.Popen(['explorer', d])
                else:
                    subprocess.Popen(['xdg-open', d])
                self._json(200, {'ok': True})
            except Exception as e:
                self._json(500, {'ok': False, 'message': str(e)})
            return

        if path == '/api/pre_approve':
            body = self._read_body()
            filename = body.get('filename', '')
            size = body.get('size', 0)
            ip = self._client_ip()
            if not filename:
                self._json(400, {'ok': False, 'message': '文件名为空'})
                return
            upload_id = uuid.uuid4().hex[:12]
            state['uploads'][upload_id] = {
                'filename': filename,
                'saved_as': '',
                'size': size,
                'ip': ip,
                'time': time.time(),
                'status': 'pre_pending',
            }
            save_state()
            self._json(200, {'ok': True, 'id': upload_id, 'status': 'pre_pending'})
            return

        if path == '/api/approve':
            body = self._read_body()
            uid = body.get('id')
            rec = state['uploads'].get(uid)
            if not rec:
                self._json(404, {'ok': False})
                return
            if rec['status'] == 'pre_pending':
                rec['status'] = 'pre_approved'
            else:
                rec['status'] = 'approved'
            save_state()
            self._json(200, {'ok': True})
            return

        if path == '/api/reject':
            body = self._read_body()
            uid = body.get('id')
            rec = state['uploads'].get(uid)
            if not rec:
                self._json(404, {'ok': False})
                return
            rec['status'] = 'rejected'
            save_state()
            self._json(200, {'ok': True})
            return

        if path == '/api/block':
            body = self._read_body()
            ip = body.get('ip')
            if ip and ip not in state['blocked_ips']:
                state['blocked_ips'].append(ip)
                for u in state['uploads'].values():
                    if u['ip'] == ip and u['status'] in ('pending', 'pre_pending'):
                        u['status'] = 'rejected'
                save_state()
            self._json(200, {'ok': True})
            return

        if path == '/api/delete':
            body = self._read_body()
            uid = body.get('id')
            delete_file = body.get('delete_file', False)
            rec = state['uploads'].get(uid)
            if not rec:
                self._json(404, {'ok': False, 'message': '记录不存在'})
                return
            if delete_file and rec.get('saved_as'):
                fp = os.path.join(_upload_dir(), rec['saved_as'])
                try:
                    os.remove(fp)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            del state['uploads'][uid]
            save_state()
            self._json(200, {'ok': True})
            return

        if path == '/api/clear':
            body = self._read_body()
            delete_files = body.get('delete_files', False)
            for rec in state['uploads'].values():
                if rec['status'] in ('pending', 'pre_pending'):
                    rec['status'] = 'rejected'
            if delete_files:
                for rec in state['uploads'].values():
                    if rec.get('saved_as'):
                        fp = os.path.join(_upload_dir(), rec['saved_as'])
                        try:
                            os.remove(fp)
                        except (FileNotFoundError, OSError):
                            pass
            state['uploads'].clear()
            save_state()
            self._json(200, {'ok': True})
            return

        if path == '/api/clear_my_uploads':
            ip = self._client_ip()
            to_remove = [uid for uid, rec in state['uploads'].items() if rec.get('ip') == ip]
            for uid in to_remove:
                del state['uploads'][uid]
            save_state()
            self._json(200, {'ok': True, 'count': len(to_remove)})
            return

        if path == '/api/open_file':
            import subprocess, platform
            body = self._read_body()
            uid = body.get('id')
            rec = state['uploads'].get(uid)
            if not rec:
                self._json(404, {'ok': False, 'message': '文件不存在'})
                return
            file_path = os.path.join(_upload_dir(), rec['saved_as'])
            if not os.path.exists(file_path):
                self._json(404, {'ok': False, 'message': '文件已被删除'})
                return
            try:
                if platform.system() == 'Darwin':
                    subprocess.Popen(['open', '-R', file_path])
                elif platform.system() == 'Windows':
                    subprocess.Popen(['explorer', '/select,', file_path])
                else:
                    subprocess.Popen(['xdg-open', os.path.dirname(file_path)])
                self._json(200, {'ok': True})
            except Exception as e:
                self._json(500, {'ok': False, 'message': str(e)})
            return

        self.send_error(404)

    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        raw = self.rfile.read(length) if length else b'{}'
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return {}

    def log_message(self, fmt, *args):
        pass


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=None)
    cli_args, _ = parser.parse_known_args()

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    load_state()

    port = cli_args.port or state['settings'].get('port', 8878)
    state['settings']['port'] = port
    save_state()

    local_ip = get_local_ip()
    server = ThreadedHTTPServer(('0.0.0.0', port), Handler)

    print(f'管理页面: http://localhost:{port}/')
    print(f'上传页面: http://{local_ip}:{port}/c')
    webbrowser.open(f'http://localhost:{port}/')

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
