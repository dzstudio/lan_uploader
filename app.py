from flask import Flask, render_template, request, jsonify
import os
import uuid

app = Flask(__name__)

UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'uploads')
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024 * 1024  # 5GB max

os.makedirs(UPLOAD_FOLDER, exist_ok=True)


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/upload', methods=['POST'])
def upload():
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '没有文件'}), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify({'success': False, 'message': '文件名为空'}), 400

    # Generate unique filename to avoid conflicts
    ext = os.path.splitext(file.filename)[1]
    unique_name = f"{uuid.uuid4().hex}{ext}"
    save_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_name)

    try:
        file.save(save_path)
        return jsonify({
            'success': True,
            'message': '上传成功',
            'filename': file.filename,
            'saved_as': unique_name,
            'size': os.path.getsize(save_path)
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/files', methods=['GET'])
def list_files():
    files = []
    for f in os.listdir(UPLOAD_FOLDER):
        path = os.path.join(UPLOAD_FOLDER, f)
        if os.path.isfile(path):
            files.append({
                'name': f,
                'size': os.path.getsize(path),
                'time': os.path.getmtime(path)
            })
    files.sort(key=lambda x: x['time'], reverse=True)
    return jsonify(files)


if __name__ == '__main__':
    print(f"上传目录: {UPLOAD_FOLDER}")
    print("访问 http://localhost:8088 开始上传文件")
    app.run(host='0.0.0.0', port=8088, debug=False, threaded=True)
