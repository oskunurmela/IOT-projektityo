from flask import Flask, render_template, request, jsonify
from datetime import datetime

app = Flask(__name__)

temp_history = []

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/update', methods=['POST'])
def update_temp():
    data = request.get_json()
    if data and 'temperature' in data:
        temp_history.append({
            "time": datetime.now().strftime("%H:%M:%S"),
            "value": data['temperature']
        })
        if len(temp_history) > 50: temp_history.pop(0)
    return "OK", 200

@app.route('/api/data')
def get_data():
    return jsonify(temp_history)