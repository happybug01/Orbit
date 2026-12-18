"""Alignement du son sur l'image, pour un partage d'écran en direct.

Le son et l'image viennent du **même** appareil : leurs estampilles (`at`) sont
donc prises sur la même horloge, celle de l'hôte. Le spectateur, lui, a sa propre
horloge ; il apprend le décalage en regardant arriver les trames, puis place
chaque morceau de son à l'instant où son estampille correspond à l'image
affichée.

Trois règles, volontairement simples :

* un morceau **en avance** attend son tour (au plus ``MAX_WAIT`` secondes) ;
* un morceau **en retard** de plus de ``LATE`` secondes est jeté : mieux vaut un
  trou qu'un décalage qui s'installe ;
* le décalage appris est lissé (moyenne) pour ne pas sursauter à chaque trame.

Tout est en secondes, en temps réel (`time.time` côté hôte, `perf_counter` côté
spectateur) ; aucune dépendance.
"""

from __future__ import annotations

from dataclasses import dataclass, field

LATE = 0.35        # au-delà, le son est trop en retard : on le jette
MAX_WAIT = 0.60    # au-delà, on ne fait pas attendre le son indéfiniment
SMOOTHING = 0.25   # poids de la nouvelle mesure dans le décalage lissé


@dataclass
class Clock:
    """Correspondance entre l'horloge de l'hôte et celle du spectateur."""

    media: float = 0.0        # dernière estampille vue (horloge de l'hôte)
    local: float = 0.0        # instant local où elle a été vue
    known: bool = False
    offset: float = 0.0       # local - média, lissé
    samples: int = 0
    history: list[float] = field(default_factory=list)

    def observe(self, media_at: float, local_now: float) -> float:
        """Enregistre une estampille vue à ``local_now`` ; renvoie le décalage."""
        self.media = float(media_at)
        self.local = float(local_now)
        self.known = True
        delta = local_now - float(media_at)
        if not self.history:
            self.offset = delta
        else:
            # une mesure aberrante (trame très en retard) ne doit pas tout casser
            spread = abs(delta - self.offset)
            weight = SMOOTHING if spread < 1.0 else 0.05
            self.offset += weight * (delta - self.offset)
        self.samples += 1
        self.history.append(delta)
        del self.history[:-32]
        return self.offset

    def to_local(self, media_at: float) -> float:
        """Instant local où une estampille média correspond, au mieux."""
        return float(media_at) + self.offset

    def media_now(self, local_now: float) -> float:
        """Estampille média « maintenant », d'après la dernière trame vue."""
        if not self.known:
            return float(local_now)
        return float(local_now) - self.offset


def plan(chunk_at: float, clock: Clock, local_now: float,
         late: float = LATE, max_wait: float = MAX_WAIT) -> tuple[str, float]:
    """Que faire d'un morceau de son arrivé maintenant ?

    Renvoie ``("play", délai)`` (délai en secondes, 0 = tout de suite),
    ``("drop", 0)`` s'il est trop en retard, ou ``("wait", délai)`` s'il est trop
    en avance pour être joué tout de suite.
    """
    if not clock.known:
        return "play", 0.0
    delay = clock.to_local(float(chunk_at)) - float(local_now)
    if delay < -late:
        return "drop", 0.0
    if delay > max_wait:
        return "wait", max_wait
    return "play", max(0.0, delay)


def offset_ms(clock: Clock) -> float:
    """Décalage courant, en millisecondes (pour l'affichage)."""
    return round(clock.offset * 1000.0, 1) if clock.known else 0.0
