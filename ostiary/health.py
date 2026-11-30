"""Durable sensor and transport supervision, independent of zone position."""

from pydantic import Field

from .config import Sensor
from .core.zones import Model, Policy
from .homeowner import exercise
from .store import Notice

WEEK = 7 * 24 * 3600
LINK_GRACE = 30  # Allow the initial connection and retained bridge status to arrive.


class Health(Model):
    started_at: float | None = None
    last_at: float | None = None
    next_summary: float | None = None
    last_seen: dict[str, float] = Field(default_factory=dict)
    silent: tuple[str, ...] = ()
    low: tuple[str, ...] = ()
    links: dict[str, bool] = Field(default_factory=dict)
    waiting_since: dict[str, float] = Field(default_factory=dict)
    down: tuple[str, ...] = ()


def health_step(
    health: Health,
    policy: Policy,
    now: float,
    *,
    zone: str | None = None,
    reported_at: float | None = None,
    battery: int | None = None,
    link: str | None = None,
    up: bool | None = None,
    low_battery: int = 20,
    startup: bool = False,
    sensors: dict[str, Sensor] | None = None,
) -> tuple[Health, list[Notice]]:
    """Commit the returned snapshot and notices in the same alarm transaction."""
    windows = {z.name: z.freshness for z in policy.zones}
    seen = {k: v for k, v in health.last_seen.items() if k in windows}
    silent = set(health.silent) & windows.keys()
    low = set(health.low) & windows.keys()
    notices: list[Notice] = []

    def note(message: str, sensor: str | None = None) -> None:
        notices.append(Notice(kind="health", message=message, zone=sensor))

    started = health.started_at if health.started_at is not None else now
    summary = health.next_summary if health.next_summary is not None else now + WEEK
    links = dict(health.links)
    waiting = dict(health.waiting_since)
    down = set(health.down)
    if health.last_at is not None and now < health.last_at:
        # Times from the old clock cannot establish health on the new timeline.
        seen.clear()
        started, summary = now, now + WEEK
        waiting = dict.fromkeys(waiting, now)
    if startup or health.started_at is None:
        links.clear()
        waiting = {"mqtt": now}

    if (
        zone is not None
        and zone in windows
        and reported_at is not None
        and 0 <= now - reported_at <= windows[zone]
        and reported_at >= seen.get(zone, reported_at)
    ):
        info = (sensors or {}).get(zone)
        label = info.display_name if info else zone
        seen[zone] = reported_at
        if zone in silent:
            silent.remove(zone)
            note(f"Sensor reporting again: {label}", zone)
        if battery is not None and 0 <= battery <= 100:
            if battery <= low_battery and zone not in low:
                low.add(zone)
                message = f"Low battery: {label} ({battery}%)"
                if info:
                    message += f". Replace its battery. {exercise(info)}"
                note(message, zone)
            elif battery > low_battery and zone in low:
                low.remove(zone)
                note(f"Battery recovered: {label} ({battery}%)", zone)

    for name, window in windows.items():
        if now - seen.get(name, started) > window and name not in silent:
            silent.add(name)
            info = (sensors or {}).get(name)
            message = (
                f"{info.display_name} hasn't checked in. {exercise(info)}"
                if info
                else f"Silent sensor: {name}"
            )
            note(message, name)

    if link in ("mqtt", "coordinator") and link is not None and up is not None:
        if link == "mqtt" and up and not links.get("mqtt"):
            links.pop("coordinator", None)
            waiting["coordinator"] = now
        if link == "mqtt" and not up:
            links.pop("coordinator", None)
            waiting.pop("coordinator", None)
        # A bridge announcement is meaningful only while the broker is connected.
        if link == "mqtt" or links.get("mqtt"):
            links[link] = up
            waiting.pop(link, None)

    for name in ("mqtt", "coordinator"):
        unavailable = links.get(name) is False or (
            name in waiting and now - waiting[name] >= LINK_GRACE
        )
        if unavailable and name not in down:
            down.add(name)
            action = (
                "Check power to the Pi and the Mosquitto service."
                if name == "mqtt"
                else ("Check the coordinator power, network cable and PoE switch.")
            )
            note(f"{name} down. {action}")
        elif links.get(name) is True and name in down:
            down.remove(name)
            note(f"{name} recovered")

    if now >= summary:
        detail = ", ".join(
            f"{name} {'down' if name in down else 'up' if links.get(name) else 'unconfirmed'}"
            for name in ("mqtt", "coordinator")
        )
        note(
            f"Weekly health: {len(windows)} sensors, {len(silent)} silent, "
            f"{len(low)} low battery; {detail}"
        )
        summary = now + WEEK  # A long outage produces one current summary.

    result = Health(
        started_at=started,
        next_summary=summary,
        last_seen=seen,
        low=tuple(sorted(low)),
        silent=tuple(sorted(silent)),
        links=links,
        waiting_since=waiting,
        down=tuple(sorted(down)),
        last_at=health.last_at,
    )
    if result != health:
        result = result.model_copy(update={"last_at": now})
    return result, notices
