"""
computer_vision.py

This module provides computer vision utilities, including YOLOv8-based person detection.
"""
import logging
import os
import threading
from dataclasses import dataclass

from ultralytics import YOLO

from .config import Config

PERSON_CLASS_ID = 0  # COCO class index; also index 0 in person-only models
PERSON_LABEL = "person"


@dataclass(frozen=True)
class LabeledBox:
    """One YOLO box with its subject label ("person" or a COCO animal)."""

    box: tuple[int, int, int, int]
    label: str = PERSON_LABEL

# Singleton YOLOv8 model loader


class YOLOv8ModelSingleton:
    """
    Singleton class for loading and providing access to a YOLOv8 model instance.
    Ensures that the model is loaded only once per process, even in multithreaded environments.
    """
    _instances: dict[str, "YOLOv8ModelSingleton"] = {}
    _lock = threading.Lock()

    def __init__(self, model_path='yolov8n.pt'):
        if not hasattr(self, '_model'):
            if not os.path.exists(model_path):
                logging.info(
                    "YOLO weights not found at %s; Ultralytics will download them on first use",
                    model_path,
                )
            self._model = YOLO(model_path)

    def __new__(cls, model_path='yolov8n.pt'):
        """
        Create or return the singleton instance of the YOLOv8 model.

        Args:
            model_path (str): Path to the YOLOv8 model weights file.

        Returns:
            YOLOv8ModelSingleton: The singleton instance containing the loaded model.
        """
        if model_path not in cls._instances:
            with cls._lock:
                if model_path not in cls._instances:
                    instance = super().__new__(cls)
                    cls._instances[model_path] = instance
        return cls._instances[model_path]

    @property
    def model(self):
        """
        Returns the loaded YOLOv8 model instance.

        Returns:
            YOLO: The loaded YOLOv8 model.
        """
        return self._model


def _predict_subject_boxes(source, model_path: str | None) -> list[LabeledBox]:
    """Run ONE inference pass for persons plus enabled animals.

    ``classes`` filters inside NMS instead of after it, so the other COCO
    classes cost nothing, and ``verbose=False`` keeps Ultralytics' per-frame
    console output out of the rotating log. Each kept box carries its
    subject label so the service can route animals dot-only without a
    second pass.
    """
    model = YOLOv8ModelSingleton(model_path or Config.YOLO_MODEL_PATH).model
    allowed_ids = Config.yolo_subject_classes()
    allowed_names = {PERSON_LABEL} | set(Config.yolo_animal_classes())
    results = model.predict(
        source,
        classes=allowed_ids,
        conf=Config.YOLO_CONF,
        iou=Config.YOLO_IOU,
        imgsz=Config.YOLO_IMGSZ,
        max_det=Config.YOLO_MAX_DET,
        verbose=False,
    )
    boxes: list[LabeledBox] = []
    for result in results:
        names = getattr(result, "names", None) or model.names
        for box in result.boxes:
            class_id = int(box.cls[0])
            # Custom weights may not share COCO's index, so confirm by name.
            label = names.get(class_id)
            if label not in allowed_names:
                continue
            x1, y1, x2, y2 = (int(value) for value in box.xyxy[0])
            boxes.append(LabeledBox(box=(x1, y1, x2, y2), label=str(label)))
    return boxes


def _predict_person_boxes(source, model_path: str | None) -> list[tuple[int, int, int, int]]:
    """Person boxes only (backward-compatible plain-tuple shape)."""
    return [
        item.box for item in _predict_subject_boxes(source, model_path)
        if item.label == PERSON_LABEL
    ]


def subject_boxes_yolov8_frame(frame, model_path: str | None = None) -> list[LabeledBox]:
    """Return labeled person/animal boxes from one YOLO pass over ``frame``."""
    return _predict_subject_boxes(frame, model_path)


def person_boxes_yolov8_frame(frame, model_path: str | None = None) -> list[tuple[int, int, int, int]]:
    """
    Return bounding boxes of people detected in the frame using YOLOv8.

    Args:
        frame: cv2 image array.
        model_path (str): Path to the YOLOv8 model weights file. Defaults to
            ``Config.YOLO_MODEL_PATH``.

    Returns:
        list[tuple[int, int, int, int]]: Person boxes as (x1, y1, x2, y2).
    """
    return _predict_person_boxes(frame, model_path)


def person_detected_yolov8_frame(frame, model_path: str | None = None) -> bool:
    """
    Detects whether a person is present in the given cv2 frame using YOLOv8.

    Args:
        frame: cv2 image array.
        model_path (str): Path to the YOLOv8 model weights file.

    Returns:
        bool: True if a person is detected in the frame, False otherwise.
    """
    return bool(person_boxes_yolov8_frame(frame, model_path))


def person_detected_yolov8(image_path, model_path: str | None = None) -> bool:
    """
    Detects whether a person is present in the given image using YOLOv8.

    Args:
        image_path (str): Path to the image file to analyze.
        model_path (str): Path to the YOLOv8 model weights file.

    Returns:
        bool: True if a person is detected in the image, False otherwise.
    """
    return bool(_predict_person_boxes(image_path, model_path))
