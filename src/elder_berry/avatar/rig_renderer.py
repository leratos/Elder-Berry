"""Reversibler Kopf-Rig-Preflight fuer Saleria.

Der Renderer konsumiert den bestehenden :class:`RenderPlan`, fuehrt aber
keine Verhaltenslogik aus. Emotion, Blink/Idle und Lip-Sync bleiben damit in
ihren bewaehrten Komponenten; dieser Prototyp prueft ausschliesslich, ob Kopf,
Augen und Mund in einem lokalen Koordinatensystem gemeinsam geneigt werden
koennen.

Es gibt absichtlich kein produktives Wiring und keinen Asset-Loader. Aufrufer
injizieren Surfaces und lokale Ankerpunkte. So kann der Preflight nur mit
synthetischen Testassets betrieben werden, ohne bestehende Assets oder den
``LayeredSpriteRenderer`` zu veraendern.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

try:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
except ImportError:
    pygame = None  # type: ignore[assignment, unused-ignore]

from elder_berry.avatar.render_plan import OPAQUE_ALPHA, RenderPlan

DEFAULT_MAX_HEAD_ANGLE = 10.0
_FEATURE_NAMES = ("eye_left", "eye_right", "mouth")


class RigRenderer:
    """Komponiert und neigt eine injizierte Kopfgruppe als eine Einheit.

    ``plan.body`` bezeichnet im Preflight die synthetische Kopf-Basis. Augen,
    Mund und optionaler Effekt werden an lokalen Top-Left-Ankern darauf
    gezeichnet. Danach wird die komplette Gruppe um einen expliziten lokalen
    Drehpunkt gedreht und dieser auf einem Welt-Anker positioniert. Spaetere
    Arbeitspakete muessen Body und Kopf im Datenmodell trennen, bevor
    produktive Assets angebunden werden.
    """

    def __init__(
        self,
        *,
        components: Mapping[str, "pygame.Surface"],
        canvas_size: tuple[int, int],
        head_size: tuple[int, int],
        head_pivot: tuple[int, int],
        head_anchor: tuple[int, int],
        feature_anchors: Mapping[str, tuple[int, int]],
        max_head_angle: float = DEFAULT_MAX_HEAD_ANGLE,
    ) -> None:
        """Initialisiert den isolierten Renderer mit injizierter Geometrie.

        Args:
            components: Komponenten-Key zu bereits geladener Surface.
            canvas_size: Groesse der transparenten Ausgabe.
            head_size: Groesse des lokalen Kopf-Koordinatensystems.
            head_pivot: Lokaler Drehpunkt innerhalb der Kopfgruppe.
            head_anchor: Ziel des Drehpunkts auf dem Ausgabecanvas.
            feature_anchors: Lokale Top-Left-Anker fuer beide Augen und Mund.
            max_head_angle: Symmetrische Winkelgrenze in Grad (Default 10).

        Raises:
            RuntimeError: wenn pygame nicht installiert ist.
            ValueError: bei ungueltiger Geometrie oder fehlenden Ankern.
        """
        if pygame is None:
            raise RuntimeError("RigRenderer benoetigt pygame")
        if min(*canvas_size, *head_size) <= 0:
            raise ValueError("Canvas- und Kopfgroesse muessen positiv sein")
        if max_head_angle <= 0:
            raise ValueError("max_head_angle muss positiv sein")
        if not (0 <= head_pivot[0] <= head_size[0]) or not (
            0 <= head_pivot[1] <= head_size[1]
        ):
            raise ValueError("head_pivot muss innerhalb der Kopfgruppe liegen")

        missing_anchors = set(_FEATURE_NAMES).difference(feature_anchors)
        if missing_anchors:
            missing = ", ".join(sorted(missing_anchors))
            raise ValueError(f"Fehlende Feature-Anker: {missing}")

        self._components = dict(components)
        self._canvas_size = canvas_size
        self._head_size = head_size
        self._head_pivot = head_pivot
        self._head_anchor = head_anchor
        self._feature_anchors = {
            name: feature_anchors[name] for name in _FEATURE_NAMES
        }
        self._max_head_angle = float(max_head_angle)

    @property
    def max_head_angle(self) -> float:
        """Symmetrische Winkelgrenze des Preflights in Grad."""
        return self._max_head_angle

    def clamp_head_angle(self, angle: float) -> float:
        """Begrenzt eine Kopfneigung deterministisch auf den erlaubten Bereich."""
        return max(-self._max_head_angle, min(self._max_head_angle, float(angle)))

    def render(
        self,
        plan: RenderPlan,
        *,
        head_angle: float = 0.0,
    ) -> "pygame.Surface":
        """Rendert einen Plan als gemeinsam geneigte Kopfgruppe.

        ``RenderPlan`` bleibt die einzige Quelle fuer die ausgewaehlten Augen-
        und Mund-Keys. Ein gleichzeitig aufgeloester Blink- und Sprechzustand
        kann deshalb ohne Sonderlogik waehrend der Neigung dargestellt werden.

        Args:
            plan: Bereits aufgeloester Layerplan.
            head_angle: Gewuenschte Neigung; Werte ausserhalb des Limits werden
                auf ``+-max_head_angle`` begrenzt.

        Returns:
            Neue transparente Surface in ``canvas_size``.

        Raises:
            KeyError: wenn ein vom Plan benoetigter Komponenten-Key fehlt.
        """
        group = pygame.Surface(self._head_size, flags=pygame.SRCALPHA)
        group.fill((0, 0, 0, 0))

        self._blit_required(group, plan.body, (0, 0))
        self._blit_required(
            group, plan.eye_left, self._feature_anchors["eye_left"]
        )
        self._blit_required(
            group, plan.eye_right, self._feature_anchors["eye_right"]
        )
        self._blit_required(group, plan.mouth, self._feature_anchors["mouth"])
        if plan.effect is not None:
            self._blit_required(group, plan.effect, (0, 0))

        pivoted = self._center_on_pivot(group)
        angle = self.clamp_head_angle(head_angle)
        rotated = pygame.transform.rotate(pivoted, -angle)
        if plan.alpha < OPAQUE_ALPHA:
            rotated.set_alpha(max(0, plan.alpha))

        canvas = pygame.Surface(self._canvas_size, flags=pygame.SRCALPHA)
        canvas.fill((0, 0, 0, 0))
        center = (self._head_anchor[0], self._head_anchor[1] + plan.y_offset)
        canvas.blit(rotated, rotated.get_rect(center=center))
        return canvas

    def _center_on_pivot(self, group: "pygame.Surface") -> "pygame.Surface":
        """Polstert die Kopfgruppe so, dass ihr lokaler Pivot im Zentrum liegt."""
        width, height = self._head_size
        pivot_x, pivot_y = self._head_pivot
        radius_x = max(pivot_x, width - pivot_x)
        radius_y = max(pivot_y, height - pivot_y)
        pivoted = pygame.Surface(
            (radius_x * 2, radius_y * 2), flags=pygame.SRCALPHA
        )
        pivoted.fill((0, 0, 0, 0))
        pivoted.blit(group, (radius_x - pivot_x, radius_y - pivot_y))
        return pivoted

    def _blit_required(
        self,
        target: "pygame.Surface",
        component_key: str,
        position: tuple[int, int],
    ) -> None:
        """Blittet eine Komponente oder meldet einen unvollstaendigen Plan."""
        try:
            component = self._components[component_key]
        except KeyError:
            raise KeyError(f"Rig-Komponente fehlt: {component_key}") from None
        target.blit(component, position)
