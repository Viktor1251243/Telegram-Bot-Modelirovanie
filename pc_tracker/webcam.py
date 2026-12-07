"""Захват снимка с веб-камеры."""

import time
from io import BytesIO

import cv2


def get_webcam_photo():
    cap = cv2.VideoCapture(0)
    try:
        if not cap.isOpened():
            return None
        time.sleep(0.3)
        ret, frame = cap.read()
        if not ret:
            return None
        success, encoded_image = cv2.imencode('.jpg', frame)
        if not success:
            return None
        buf = BytesIO(encoded_image.tobytes())
        buf.name = 'webcam.jpg'
        return buf
    except Exception as e:
        print(f"Ошибка при обращении к веб-камере: {e}")
        return None
    finally:
        # освобождаем камеру при любом исходе, иначе она останется занятой
        try:
            cap.release()
        except Exception:
            pass
