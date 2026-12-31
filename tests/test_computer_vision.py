"""Single-pass labeled YOLO detection (person + dot-only animals)."""

from src import computer_vision
from src.computer_vision import PERSON_LABEL, LabeledBox


class _Box:
    def __init__(self, class_id, box):
        self.cls = [class_id]
        self.xyxy = [box]


class _Result:
    names = {0: "person", 14: "bird", 16: "dog", 15: "cat", 2: "car"}

    def __init__(self, boxes):
        self.boxes = boxes


class _Model:
    names = _Result.names

    def __init__(self):
        self.calls = []

    def predict(self, source, **kwargs):
        self.calls.append(kwargs)
        return [_Result([
            _Box(0, (1, 2, 30, 90)),
            _Box(16, (40, 60, 70, 90)),
            _Box(2, (0, 0, 5, 5)),  # car: never in the class filter
        ])]


class _Singleton:
    def __init__(self, model):
        self.model = model


def test_one_pass_keeps_person_and_animal_labels(monkeypatch):
    from src.config import Config

    monkeypatch.setattr(Config, "YOLO_ANIMAL_CLASSES_RAW", None)
    model = _Model()
    monkeypatch.setattr(
        computer_vision.YOLOv8ModelSingleton, "model",
        property(lambda self: model))

    subjects = computer_vision.subject_boxes_yolov8_frame(object())

    assert len(model.calls) == 1
    classes = model.calls[0]["classes"]
    assert 0 in classes and 16 in classes  # person + dog in the one pass
    assert subjects == [
        LabeledBox(box=(1, 2, 30, 90), label=PERSON_LABEL),
        LabeledBox(box=(40, 60, 70, 90), label="dog"),
    ]
    # Backward-compatible person-only helper still returns plain tuples.
    assert computer_vision.person_boxes_yolov8_frame(object()) == [(1, 2, 30, 90)]


def test_blank_animal_classes_predict_person_only(monkeypatch):
    from src.config import Config

    monkeypatch.setattr(Config, "YOLO_ANIMAL_CLASSES_RAW", "")
    model = _Model()
    monkeypatch.setattr(
        computer_vision.YOLOv8ModelSingleton, "model",
        property(lambda self: model))

    subjects = computer_vision.subject_boxes_yolov8_frame(object())

    assert model.calls[0]["classes"] == [0]
    assert [s.label for s in subjects] == [PERSON_LABEL]
