"""Line protocol shared by the Godot GUI backend and its worker subprocess."""

from __future__ import annotations

EVENT_PREFIX = "@@JNT_EVENT@@ "
# Emitted once after OCR and text cleanup have finished and the parsed document
# has been written.  The backend may start the next queued book's OCR while
# this worker continues with glossary generation, translation and export.
EVENT_OCR_ORGANIZED = "ocr_organized"
