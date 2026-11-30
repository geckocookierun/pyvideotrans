# Quick add text to video: timed horizontal/vertical text overlays


def openwin():
    from videotrans.component.quick_text import QUICKTEXT
    from pathlib import Path
    from videotrans.component.quick_text import RESULT_DIR
    Path(RESULT_DIR).mkdir(parents=True, exist_ok=True)
    return QUICKTEXT()
