"""tabs.neon_companion — Procedural neon-face mascot with 3D atomic orbital physics [REW-4].

Decoupled from tabs/mini_hud.py to isolate canvas rendering lifecycle from desktop HUD dialog.
"""
from __future__ import annotations

import math
import os
import time
from typing import Optional

from PyQt6.QtCore import (
    QPoint,
    QPointF,
    QRectF,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImageReader,
    QLinearGradient,
    QMovie,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QWidget,
)

from logging_config import get_logger

logger = get_logger(name="NeonCompanion")


class NeonCompanionWidget(QWidget):
    """Procedural neon-face mascot with a low-cost idle animation."""

    activated = pyqtSignal()
    context_requested = pyqtSignal(QPoint)
    roaming_changed = pyqtSignal(bool)
    hidden_by_user = pyqtSignal()

    STATES = ("idle", "working", "attention", "success")
    STATE_COLORS = {
        "idle": QColor(95, 255, 185),
        "working": QColor(79, 225, 255),
        "attention": QColor(255, 190, 75),
        "success": QColor(147, 255, 115),
    }
    STATE_LABELS = {
        "idle": "READY",
        "working": "WORKING",
        "attention": "ATTENTION",
        "success": "SUCCESS",
    }

    # 5 Atomic Orbital Rings tilted in 3D around the head (Euler tilt_z, tilt_x, radius, speed, particles)
    _ATOMIC_RINGS = (
        (-65, 55, 96.0, 1.4, 2),
        (-28, 62, 102.0, -1.2, 2),
        (8, 48, 93.0, 1.6, 2),
        (42, 64, 100.0, -1.3, 2),
        (78, 52, 97.0, 1.5, 2),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 240)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Kokertech AI Floating Companion")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._phase = 0.0
        self._paused = False
        self._state = "idle"
        self._pack_root = ""
        self._artwork_path = ""
        self._pixmap: Optional[QPixmap] = None
        self._movie: Optional[QMovie] = None
        self._roaming = False
        self._roam_velocity = QPointF(1.8, 1.2)
        self._press_global: Optional[QPoint] = None
        self._drag_offset: Optional[QPoint] = None
        self._dragged = False
        self.setMouseTracking(True)
        self._target_look = QPointF(0.0, 0.0)
        self._current_look = QPointF(0.0, 0.0)
        self._last_cursor_pos = (-1, -1)
        self._last_cursor_move_time = time.time()
        self._manual_gaze_until = 0.0

        # Precompute unit atomic orbital ring geometry
        self._precomputed_rings = []
        for tz_deg, tx_deg, r, spd, n_parts in self._ATOMIC_RINGS:
            tz = math.radians(tz_deg)
            tx = math.radians(tx_deg)
            back_pts = []
            for step in range(33):
                t = math.pi + (step / 32.0) * math.pi
                x1 = r * math.cos(t)
                y1 = r * math.sin(t) * math.cos(tx)
                px = x1 * math.cos(tz) - y1 * math.sin(tz)
                py = x1 * math.sin(tz) + y1 * math.cos(tz)
                back_pts.append((px, py))
            front_pts = []
            for step in range(33):
                t = (step / 32.0) * math.pi
                x1 = r * math.cos(t)
                y1 = r * math.sin(t) * math.cos(tx)
                px = x1 * math.cos(tz) - y1 * math.sin(tz)
                py = x1 * math.sin(tz) + y1 * math.cos(tz)
                front_pts.append((px, py))
            self._precomputed_rings.append({
                "r": r, "tx": tx, "tz": tz, "spd": spd, "n_parts": n_parts,
                "back_pts": back_pts, "front_pts": front_pts,
            })

        self._animation_timer = QTimer(self)
        self._animation_timer.setInterval(40)
        self._animation_timer.timeout.connect(self._advance_animation)
        self._roam_timer = QTimer(self)
        self._roam_timer.setInterval(40)
        self._roam_timer.timeout.connect(self._advance_roaming)
        self.setToolTip("Kokertech Ai Hub — click to open, drag to move, right-click for options")

    @property
    def animation_state(self) -> str:
        return self._state

    @property
    def roaming(self) -> bool:
        return self._roaming

    @property
    def character_pack(self) -> str:
        return self._pack_root

    def set_animation_state(self, state: str):
        if state not in self.STATES:
            raise ValueError(f"Unknown companion animation state: {state}")
        self._state = state
        artwork_path = self._find_pack_animation(state)
        if artwork_path != self._artwork_path:
            if self._movie is not None:
                self._movie.stop()
                self._movie.deleteLater()
                self._movie = None
            self._pixmap = None
            self._artwork_path = artwork_path
            if artwork_path:
                reader = QImageReader(artwork_path)
                if reader.supportsAnimation():
                    movie = QMovie(artwork_path, parent=self)
                    movie.setCacheMode(QMovie.CacheMode.CacheAll)
                    if movie.isValid():
                        movie.frameChanged.connect(self.update)
                        self._movie = movie
                    else:
                        movie.deleteLater()
                if self._movie is None:
                    pixmap = QPixmap(artwork_path)
                    if not pixmap.isNull():
                        self._pixmap = pixmap
            if self._movie is not None and self.isVisible() and not self._paused:
                self._movie.start()
        elif self._movie is not None and self.isVisible() and not self._paused:
            self._movie.start()
        self.update()

    def set_character_pack(self, pack_root: Optional[str]) -> bool:
        """Load a folder containing state-named animated image files."""
        if not pack_root:
            self._pack_root = ""
            self._artwork_path = ""
            self._pixmap = None
            if self._movie is not None:
                self._movie.stop()
                self._movie.deleteLater()
                self._movie = None
            self.update()
            return True
        pack_root = os.path.abspath(os.path.expanduser(pack_root))
        if not os.path.isdir(pack_root):
            return False
        if not any(
            self._find_pack_animation(state, pack_root)
            for state in (*self.STATES, "mascot", "animation")
        ):
            return False
        self._pack_root = pack_root
        self.set_animation_state(self._state)
        return True

    def _find_pack_animation(self, state: str, pack_root: Optional[str] = None) -> str:
        root = pack_root if pack_root is not None else self._pack_root
        if not root or not os.path.isdir(root):
            return ""
        supported = sorted({
            bytes(fmt).decode("ascii", errors="ignore").lower()
            for fmt in QImageReader.supportedImageFormats()
        })
        try:
            files = {name.casefold(): name for name in os.listdir(root)}
        except OSError:
            return ""
        fallback_states = (state, "idle", "mascot", "animation")
        for stem in dict.fromkeys(fallback_states):
            for extension in supported:
                filename = files.get(f"{stem}.{extension}".casefold())
                if filename is None:
                    continue
                candidate = os.path.join(root, filename)
                if os.path.isfile(candidate) and QImageReader(candidate).canRead():
                    return candidate
        return ""

    def set_roaming(self, enabled: bool):
        self._roaming = bool(enabled)
        if self._roaming:
            if self._roam_velocity.isNull():
                self._roam_velocity = QPointF(1.8, 1.2)
            if self.isVisible() and self._press_global is None:
                self._roam_timer.start()
        else:
            self._roam_timer.stop()
        self.roaming_changed.emit(self._roaming)

    def _advance_roaming(self):
        if not self._roaming or not self.isVisible() or self._press_global is not None:
            return
        target = self.window() if self.window() is not None else self
        screen = QApplication.screenAt(target.frameGeometry().center()) or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        min_x, min_y = area.x(), area.y()
        max_x = max(min_x, area.right() - target.width() + 1)
        max_y = max(min_y, area.bottom() - target.height() + 1)
        x = target.x() + self._roam_velocity.x()
        y = target.y() + self._roam_velocity.y()
        if x < min_x or x > max_x:
            self._roam_velocity.setX(-self._roam_velocity.x())
        if y < min_y or y > max_y:
            self._roam_velocity.setY(-self._roam_velocity.y())
        x = min(max(x, min_x), max_x)
        y = min(max(y, min_y), max_y)
        target.move(round(x), round(y))

    def _resume_roaming(self):
        if self._roaming and self.isVisible():
            self._roam_timer.start()

    def _advance_animation(self):
        self._phase = (self._phase + 0.045) % (math.tau * 100)
        self._update_cursor_gaze()
        self._current_look = self._current_look * 0.82 + self._target_look * 0.18
        self.update()

    def _update_cursor_gaze(self):
        """Update 3D gaze vector toward desktop cursor across the entire screen."""
        if self._press_global is not None:
            self._target_look = QPointF(0.0, 0.0)
            return

        if not self.isVisible() or self._paused:
            return

        now = time.time()
        if now < self._manual_gaze_until:
            return

        try:
            cursor_pos = QCursor.pos()
            center_global = self.mapToGlobal(QPoint(self.width() // 2, self.height() // 2))
            dx = float(cursor_pos.x() - center_global.x())
            dy = float(cursor_pos.y() - center_global.y())

            if (cursor_pos.x(), cursor_pos.y()) == self._last_cursor_pos:
                if now - self._last_cursor_move_time > 4.0:
                    self._target_look = QPointF(0.0, 0.0)
                    return
            else:
                self._last_cursor_pos = (cursor_pos.x(), cursor_pos.y())
                self._last_cursor_move_time = now

            norm_x = math.tanh(dx / 380.0)
            norm_y = math.tanh(dy / 280.0)
            self._target_look = QPointF(norm_x, norm_y)
        except (AttributeError, RuntimeError, TypeError, OSError):
            # graceful fallback: cursor position query unavailable in test/headless environment
            pass

    def set_animation_paused(self, paused: bool):
        self._paused = paused
        if paused:
            self._animation_timer.stop()
            if self._movie is not None:
                self._movie.stop()
        elif self.isVisible():
            self._animation_timer.start()
            if self._movie is not None:
                self._movie.start()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._paused:
            self._animation_timer.start()
            if self._movie is not None:
                self._movie.start()
        self._resume_roaming()

    def hideEvent(self, event):
        self._animation_timer.stop()
        self._roam_timer.stop()
        if self._movie is not None:
            self._movie.stop()
        super().hideEvent(event)

    def _draw_atomic_rings_back(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        accent: QColor,
        phase: float,
        speed_mult: float,
    ) -> None:
        """Render the back segment (z < 0) of the 5 atomic orbital rings and orbiting particles."""
        track_pen = QPen(QColor(accent.red(), accent.green(), accent.blue(), 30), 1.0, Qt.PenStyle.DotLine)
        painter.setPen(track_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for ring in self._precomputed_rings:
            poly = QPolygonF([QPointF(cx + px, cy + py) for px, py in ring["back_pts"]])
            painter.drawPolyline(poly)

        painter.setPen(Qt.PenStyle.NoPen)
        for ring in self._precomputed_rings:
            spd = ring["spd"] * speed_mult
            r = ring["r"]
            tx = ring["tx"]
            tz = ring["tz"]
            n = ring["n_parts"]
            for p_idx in range(n):
                t = (phase * spd + p_idx * (math.tau / n)) % math.tau
                z = math.sin(t)
                if z < 0:
                    x1 = r * math.cos(t)
                    y1 = r * math.sin(t) * math.cos(tx)
                    px = cx + x1 * math.cos(tz) - y1 * math.sin(tz)
                    py = cy + x1 * math.sin(tz) + y1 * math.cos(tz)
                    alpha = int(35 + 45 * (z + 1.0))
                    size = 1.0 + (z + 1.0) * 0.7
                    painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), alpha))
                    painter.drawEllipse(QPointF(px, py), size, size)

    def _draw_atomic_rings_front(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        accent: QColor,
        phase: float,
        speed_mult: float,
    ) -> None:
        """Render the front segment (z >= 0) of the 5 atomic orbital rings and glowing particles."""
        track_pen = QPen(QColor(accent.red(), accent.green(), accent.blue(), 55), 1.1, Qt.PenStyle.DotLine)
        painter.setPen(track_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for ring in self._precomputed_rings:
            poly = QPolygonF([QPointF(cx + px, cy + py) for px, py in ring["front_pts"]])
            painter.drawPolyline(poly)

        painter.setPen(Qt.PenStyle.NoPen)
        for ring in self._precomputed_rings:
            spd = ring["spd"] * speed_mult
            r = ring["r"]
            tx = ring["tx"]
            tz = ring["tz"]
            n = ring["n_parts"]
            for p_idx in range(n):
                t = (phase * spd + p_idx * (math.tau / n)) % math.tau
                z = math.sin(t)
                if z >= 0:
                    x1 = r * math.cos(t)
                    y1 = r * math.sin(t) * math.cos(tx)
                    px = cx + x1 * math.cos(tz) - y1 * math.sin(tz)
                    py = cy + x1 * math.sin(tz) + y1 * math.cos(tz)
                    alpha = int(120 + 135 * z)
                    size = 1.4 + z * 1.5
                    # Outer energy glow halo
                    painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), int(40 * z)))
                    painter.drawEllipse(QPointF(px, py), size + 2.0, size + 2.0)
                    # Luminous particle core
                    painter.setBrush(QColor(235, 255, 250, alpha))
                    painter.drawEllipse(QPointF(px, py), size, size)

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = min(self.width() / 240.0, self.height() / 270.0)
        painter.translate((self.width() - 240 * scale) / 2, (self.height() - 270 * scale) / 2)
        painter.scale(scale, scale)

        phase = self._phase
        pulse = (math.sin(phase * (2.0 if self._state == "working" else 1.4)) + 1.0) / 2.0
        bob = math.sin(phase * (1.35 if self._state == "attention" else 1.0)) * (3.5 if self._state == "success" else 2.0)
        painter.translate(0, bob)

        accent = self.STATE_COLORS[self._state]
        look = self._current_look
        shift_x = look.x() * 9.0
        shift_y = look.y() * 6.0
        tilt = look.x() * 7.5 + math.sin(phase * 0.7) * 1.5
        breath = 1.0 + 0.016 * math.sin(phase * (2.2 if self._state == "working" else 1.2))

        pixmap = self._movie.currentPixmap() if self._movie is not None and self._movie.isValid() else self._pixmap
        if pixmap is not None and not pixmap.isNull():
            # 1. Volumetric dynamic aura behind 3D character
            aura = QRadialGradient(120 + shift_x, 115 + shift_y, 110)
            aura.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 32 + int(24 * pulse)))
            aura.setColorAt(0.65, QColor(accent.red(), accent.green(), accent.blue(), 10))
            aura.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(aura)
            painter.drawEllipse(12, 10, 216, 216)

            # 2. 3D Atomic orbital rings & particles (back layer: z < 0)
            speed_mult = 1.8 if self._state == "working" else 1.0
            self._draw_atomic_rings_back(painter, 120 + shift_x, 115 + shift_y, accent, phase, speed_mult)

            # 3. 3D Animated Character Sprite with breathing, tilt, and perspective steering
            painter.save()
            painter.translate(120 + shift_x, 118 + shift_y)
            painter.rotate(tilt)
            painter.scale(breath, breath)
            painter.shear(-look.x() * 0.04, 0.0)
            painter.translate(-120, -118)

            target = QRectF(18, 12, 204, 222)
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))

            # Dynamic 3D Cybernetic Gaze Pupils clipped inside true anatomical eye sockets
            eye_dx = look.x() * 4.5
            eye_dy = look.y() * 3.2
            for eye_cx, eye_cy in ((95.0, 109.0), (144.5, 109.0)):
                socket_path = QPainterPath()
                socket_path.addEllipse(QRectF(eye_cx - 11, eye_cy - 7.5, 22, 15))
                painter.save()
                painter.setClipPath(socket_path)

                base_grad = QRadialGradient(eye_cx, eye_cy, 12)
                base_grad.setColorAt(0.0, QColor(10, 15, 25, 230))
                base_grad.setColorAt(0.85, QColor(5, 8, 15, 250))
                base_grad.setColorAt(1.0, QColor(0, 0, 0, 255))
                painter.setBrush(base_grad)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QRectF(eye_cx - 11, eye_cy - 7.5, 22, 15))

                pupil_x = eye_cx + eye_dx
                pupil_y = eye_cy + eye_dy
                pupil_grad = QRadialGradient(pupil_x, pupil_y, 7.5)
                pupil_grad.setColorAt(0.0, QColor(255, 255, 255, 255))
                pupil_grad.setColorAt(0.35, QColor(accent.red(), accent.green(), accent.blue(), 235))
                pupil_grad.setColorAt(0.8, QColor(accent.red(), accent.green(), accent.blue(), 80))
                pupil_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
                painter.setBrush(pupil_grad)
                painter.drawEllipse(QPointF(pupil_x, pupil_y), 6.5, 5.0)

                painter.setBrush(QColor(255, 255, 255, 240))
                painter.drawEllipse(QPointF(pupil_x - 1.8, pupil_y - 1.4), 1.8, 1.3)
                painter.restore()

            # 4. Animated Visor Specular Glint (sweeps across 3D glass visor & follows gaze)
            glint_phase = (phase * 0.5) % 6.0
            gx = 95 + look.x() * 28.0
            gy = 100 + look.y() * 12.0
            if glint_phase < 1.0:
                sweep_offset = (glint_phase / 1.0 - 0.5) * 80.0
                gx += sweep_offset
            glint = QLinearGradient(gx - 25, gy - 35, gx + 25, gy + 35)
            glint.setColorAt(0.0, QColor(255, 255, 255, 0))
            glint.setColorAt(0.5, QColor(255, 255, 255, 65 + int(30 * pulse)))
            glint.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glint)
            painter.drawRoundedRect(QRectF(55, 75, 130, 65), 18, 18)

            painter.restore()

            # 5. 3D Atomic orbital rings & particles (front layer: z >= 0)
            self._draw_atomic_rings_front(painter, 120 + shift_x, 115 + shift_y, accent, phase, speed_mult)

            # 6. State Badge
            painter.setPen(accent)
            painter.setFont(QFont("Consolas", 8, QFont.Weight.DemiBold))
            painter.drawText(QRectF(43, 242, 154, 18), Qt.AlignmentFlag.AlignCenter,
                             f"KOKERTECH  /  {self.STATE_LABELS[self._state]}")
            if self.hasFocus():
                painter.setPen(QPen(accent, 1.5, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(self.rect().adjusted(4, 4, -4, -4)), 12, 12)
            return

        # ── Procedural 3D Volumetric Fallback ─────────────────────────────────
        # 1. Volumetric 3D Aura
        aura = QRadialGradient(120 + shift_x, 115 + shift_y, 110)
        aura.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 35 + int(20 * pulse)))
        aura.setColorAt(0.65, QColor(18, 193, 220, 12))
        aura.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(aura)
        painter.drawEllipse(10, 8, 220, 225)

        # 2. 3D Atomic orbital rings & particles (Back Layer: z < 0)
        speed_mult = 1.8 if self._state == "working" else 1.0
        self._draw_atomic_rings_back(painter, 120 + shift_x, 115 + shift_y, accent, phase, speed_mult)

        painter.save()
        painter.translate(120 + shift_x, 118 + shift_y)
        painter.rotate(tilt)
        painter.scale(breath, breath)
        painter.translate(-120, -118)

        # 3. 3D Head Shell Path
        head = QPainterPath()
        head.moveTo(120, 24)
        head.cubicTo(165, 24, 194, 52, 195, 93)
        head.cubicTo(207, 120, 197, 168, 178, 196)
        head.cubicTo(163, 220, 144, 233, 120, 236)
        head.cubicTo(96, 233, 77, 220, 62, 196)
        head.cubicTo(43, 168, 33, 120, 45, 93)
        head.cubicTo(46, 52, 75, 24, 120, 24)
        head.closeSubpath()

        # 4. Volumetric 3D Shading inside head (ceramic/glass sphere)
        head_grad = QRadialGradient(105, 80, 120)
        head_grad.setColorAt(0.0, QColor(24, 48, 54, 220))
        head_grad.setColorAt(0.55, QColor(10, 22, 28, 235))
        head_grad.setColorAt(0.85, QColor(5, 12, 16, 245))
        head_grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 75))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(head_grad)
        painter.drawPath(head)

        # 5. 3D Spherical Point Cloud Matrix
        painter.save()
        painter.setClipPath(head)
        for row in range(15):
            norm_y = (row - 7) / 7.0
            y = 52 + row * 10
            cols = 13 - int(abs(norm_y) * 4)
            for c in range(cols):
                norm_x = (c - cols / 2.0) / (cols / 2.0)
                r_sq = norm_x**2 + norm_y**2
                if r_sq < 1.0:
                    z_sph = math.sqrt(1.0 - r_sq)
                    x = 120 + norm_x * (cols * 5.2) * (0.85 + z_sph * 0.15)
                    shimmer = (math.sin(phase * 1.8 + row * 0.6 + c * 0.4) + 1.0) / 2.0
                    alpha = int(25 + z_sph * 55 + shimmer * 75)
                    pt_r = 0.7 + z_sph * 0.8
                    painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), alpha))
                    painter.drawEllipse(QPointF(x, y), pt_r, pt_r)
        painter.restore()

        # 6. Sculpted 3D Visor / Glass Eye Plate
        visor = QPainterPath()
        visor.moveTo(60, 88)
        visor.cubicTo(70, 78, 105, 82, 120, 88)
        visor.cubicTo(135, 82, 170, 78, 180, 88)
        visor.cubicTo(192, 98, 188, 138, 172, 146)
        visor.cubicTo(158, 153, 142, 132, 120, 130)
        visor.cubicTo(98, 132, 82, 153, 68, 146)
        visor.cubicTo(52, 138, 48, 98, 60, 88)
        visor.closeSubpath()

        visor_grad = QLinearGradient(60, 80, 180, 150)
        visor_grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 45))
        visor_grad.setColorAt(0.5, QColor(10, 35, 42, 140))
        visor_grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 25))
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 140), 1.2))
        painter.setBrush(visor_grad)
        painter.drawPath(visor)

        # 7. Animated Specular Visor Gleam
        gleam_phase = (phase * 0.6) % 5.0
        if gleam_phase < 1.2:
            gx = 40 + (gleam_phase / 1.2) * 160
            painter.save()
            painter.setClipPath(visor)
            gleam = QLinearGradient(gx - 20, 70, gx + 20, 150)
            gleam.setColorAt(0.0, QColor(255, 255, 255, 0))
            gleam.setColorAt(0.5, QColor(255, 255, 255, 90))
            gleam.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gleam)
            painter.drawRect(40, 70, 160, 90)
            painter.restore()

        # 8. Cybernetic Circuit Traces (3D layered)
        traces = QPainterPath()
        traces.moveTo(68, 88); traces.lineTo(82, 88); traces.lineTo(92, 102); traces.lineTo(92, 128); traces.lineTo(84, 146)
        traces.moveTo(172, 88); traces.lineTo(158, 88); traces.lineTo(148, 102); traces.lineTo(148, 128); traces.lineTo(156, 146)
        traces.moveTo(106, 216); traces.lineTo(120, 222); traces.lineTo(134, 216)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 185), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(traces)

        # Solder nodes
        painter.setBrush(QColor(230, 255, 245, 220))
        for pt in [(92, 102), (92, 128), (84, 146), (148, 102), (148, 128), (156, 146), (120, 222)]:
            painter.drawEllipse(QPointF(pt[0], pt[1]), 1.8, 1.8)

        # 9. Realistic 3D Cybernetic Eyes
        blink_phase = phase % 5.5
        eye_open = 0.08 if blink_phase < 0.22 else 1.0
        eye_h = 16.0 * eye_open
        gaze_x = look.x() * 6.5 + math.sin(phase * 0.5) * 1.2
        gaze_y = look.y() * 4.5

        for eye_cx in (88, 152):
            socket = QRadialGradient(eye_cx, 114, 18)
            socket.setColorAt(0.0, QColor(5, 18, 22, 240))
            socket.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 120))
            painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 190), 1.2))
            painter.setBrush(socket)
            painter.drawEllipse(QRectF(eye_cx - 19, 114 - eye_h / 2, 38, eye_h))

            if eye_open > 0.3:
                iris = QRadialGradient(eye_cx + gaze_x, 114 + gaze_y, 11)
                iris.setColorAt(0.0, QColor(240, 255, 250, 245))
                iris.setColorAt(0.4, QColor(accent.red(), accent.green(), accent.blue(), 230))
                iris.setColorAt(0.85, QColor(10, 160, 180, 200))
                iris.setColorAt(1.0, QColor(5, 20, 25, 240))
                painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 220), 1.0))
                painter.setBrush(iris)
                painter.drawEllipse(QRectF(eye_cx + gaze_x - 10, 114 + gaze_y - 10 * eye_open, 20, 20 * eye_open))

                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(230, 255, 245, 180), 0.8, Qt.PenStyle.DashLine))
                painter.drawEllipse(QRectF(eye_cx + gaze_x - 6.5, 114 + gaze_y - 6.5 * eye_open, 13, 13 * eye_open))

                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 230))
                painter.drawEllipse(QRectF(eye_cx + gaze_x - 4, 110 + gaze_y, 3.5, 3.5 * eye_open))
                painter.setBrush(QColor(255, 255, 255, 140))
                painter.drawEllipse(QRectF(eye_cx + gaze_x + 2, 116 + gaze_y, 1.8, 1.8 * eye_open))

        # 10. 3D Sculpted Nose
        nose = QPainterPath()
        nose.moveTo(120, 126); nose.lineTo(116, 154); nose.cubicTo(117, 158, 123, 158, 124, 154); nose.lineTo(120, 126)
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 28))
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 140), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(nose)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(230, 255, 245, 160))
        painter.drawEllipse(QPointF(120, 154), 1.8, 1.4)

        # 11. 3D Sculpted Cyber-Lips
        lips = QPainterPath()
        lips.moveTo(102, 180)
        lips.cubicTo(112, 178, 116, 182, 120, 182)
        lips.cubicTo(124, 182, 128, 178, 138, 180)
        lips.cubicTo(128, 192, 112, 192, 102, 180)
        lips_grad = QLinearGradient(120, 178, 120, 192)
        lips_grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 90))
        lips_grad.setColorAt(0.65, QColor(15, 38, 45, 180))
        lips_grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 40))
        painter.setBrush(lips_grad)
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 180), 1.2))
        painter.drawPath(lips)

        # 12. Head Shell Outer 3D Rim Highlights (Fresnel edge glow)
        for width, alpha in ((14, 16), (7, 35), (2.2, 220)):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), alpha), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(head)

        painter.restore()

        # 13. 3D Atomic orbital rings & particles (Front Layer: z >= 0)
        self._draw_atomic_rings_front(painter, 120 + shift_x, 115 + shift_y, accent, phase, speed_mult)

        # 14. Badge
        painter.setPen(QColor(accent.red(), accent.green(), accent.blue(), 215))
        painter.setFont(QFont("Consolas", 8, QFont.Weight.DemiBold))
        painter.drawText(QRectF(43, 242, 154, 18), Qt.AlignmentFlag.AlignCenter,
                         f"KOKERTECH  /  {self.STATE_LABELS[self._state]}")
        if self.hasFocus():
            painter.setPen(QPen(accent, 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect().adjusted(4, 4, -4, -4)), 12, 12)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._roam_timer.stop()
            self._press_global = event.globalPosition().toPoint()
            self._drag_offset = self._press_global - self.window().frameGeometry().topLeft()
            self._dragged = False
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_global is not None and event.buttons() & Qt.MouseButton.LeftButton:
            global_pos = event.globalPosition().toPoint()
            if (global_pos - self._press_global).manhattanLength() >= QApplication.startDragDistance():
                self._dragged = True
                self._roam_timer.stop()
                self.window().move(global_pos - self._drag_offset)
            event.accept()
            return
        if hasattr(event, "position") and callable(event.position):
            pos = event.position()
            cx = self.width() / 2.0
            cy = self.height() / 2.0
            norm_x = max(-1.0, min(1.0, (pos.x() - cx) / max(cx, 1.0)))
            norm_y = max(-1.0, min(1.0, (pos.y() - cy) / max(cy, 1.0)))
            self._target_look = QPointF(norm_x, norm_y)
            self._manual_gaze_until = time.time() + 0.8
        try:
            super().mouseMoveEvent(event)
        except (AttributeError, TypeError):
            # graceful fallback: Qt mock or event dispatch quirk
            pass

    def leaveEvent(self, event):
        self._manual_gaze_until = 0.0
        self._target_look = QPointF(0.0, 0.0)
        try:
            super().leaveEvent(event)
        except (AttributeError, TypeError):
            # graceful fallback: Qt mock or event dispatch quirk
            pass

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._press_global is not None:
            if not self._dragged:
                self.activated.emit()
            self._press_global = None
            self._drag_offset = None
            self._resume_roaming()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        self.context_requested.emit(event.globalPos())
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit()
            event.accept()
            return
        elif key == Qt.Key.Key_Escape:
            self.hide()
            self.hidden_by_user.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def snap_to_screen(self, screen_index: int = 0, corner: str = "bottom_right", margin: int = 24) -> bool:
        """Snap companion widget to a specified screen and corner [EXT-27].

        Args:
            screen_index: Target monitor index in QGuiApplication.screens().
            corner: One of 'top_left', 'top_right', 'bottom_left', 'bottom_right'.
            margin: Pixel inset margin from screen edge.

        Returns:
            True if snap was successful, False if screen_index is invalid.
        """
        screens = QGuiApplication.screens()
        if not screens or screen_index < 0 or screen_index >= len(screens):
            return False

        target_screen = screens[screen_index]
        area = target_screen.availableGeometry()

        comp_w = self.width()
        comp_h = self.height()

        if corner == "top_left":
            x = area.left() + margin
            y = area.top() + margin
        elif corner == "top_right":
            x = area.right() - comp_w - margin
            y = area.top() + margin
        elif corner == "bottom_left":
            x = area.left() + margin
            y = area.bottom() - comp_h - margin
        else:  # bottom_right
            x = area.right() - comp_w - margin
            y = area.bottom() - comp_h - margin

        max_x = area.right() - comp_w
        max_y = area.bottom() - comp_h
        clamped_x = max(area.left(), min(x, max_x))
        clamped_y = max(area.top(), min(y, max_y))

        target = self.window() if self.window() is not None else self
        target.move(round(clamped_x), round(clamped_y))
        self.setProperty("initialPositioned", True)
        if hasattr(self, "set_roaming"):
            self.set_roaming(False)
        return True
