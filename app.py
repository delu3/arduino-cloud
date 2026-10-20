
from flask import Flask, request, jsonify
from datetime import datetime

app = Flask(__name__)

@app.route("/")
def home():
    return "Arduino Cloud Server is Running!"

@app.route("/data", methods=["POST"])
def receive_data():
    try:
        data = request.get_json()

        temperature = float(data["temperature"])
        humidity = float(data["humidity"])
        light = int(data["light"])
        sensory = int(data["sensory"])

        result = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "temperature": temperature,
            "humidity": humidity,
            "light": light,
            "sensory": sensory
        }

        print("收到 Arduino 数据：", result, flush=True)

        return jsonify({
            "status": "success",
            "message": "Data received"
        }), 200

    except (KeyError, TypeError, ValueError) as e:
        print("数据格式错误：", e, flush=True)
        return jsonify({"status": "error"}), 400

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
