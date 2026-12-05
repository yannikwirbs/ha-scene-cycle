# Scene Cycle

Hue-style scene buttons and timed scenes for Home Assistant, set up entirely through scene labels.

- Press a button to start a room's first scene, press again within 10 seconds to step through the others.
- Scenes switch on by themselves at a set time, but only in rooms whose lights are on.
- The scene button for timed scenes always starts with the scene that fits the time of day.

Scenes are made in Home Assistant's scene editor as usual. Scene Cycle only reads their area, name and labels.

## Installation

1. In HACS, add `https://github.com/yannikwirbs/ha-scene-cycle` as a custom repository (type: Integration) and install **Scene Cycle**.
2. Restart Home Assistant.
3. Add the integration under *Settings → Devices & services → Add integration → Scene Cycle*. There is nothing to configure.

## Labels

Give each scene an area, then one or more of these labels:

| Label | Meaning |
|---|---|
| `Scene: Cycle` | A normal scene, cycled by the scene buttons. |
| `At: <time>` | A scheduled scene that switches on by itself at that time. |
| `From: <time>` | A scheduled scene that the buttons offer first from that time on. Without `From`, `At` counts for both. |

`<time>` is `HH`, `HH:MM`, or `sunrise`/`sunset` with an optional offset: `At: 21`, `From: 20:30`, `At: sunset`, `From: sunset+30m`, `At: sunrise-1h`, `From: sunset+1h30m`.

**Priority:** a number at the start of the scene name orders the scenes, e.g. `10 Warm White` before `20 Cinema`. Steps of 10 leave room to insert scenes later. Unnumbered scenes come after the numbered ones, by name.

### Scheduled scenes

A scheduled scene is valid from its `From` time (or its `At` time) until the next scheduled scene of the room becomes valid, or until midnight. The day starts at midnight: before the first scheduled scene of the day, none is valid.

At its `At` time, Scene Cycle switches the room to the scene with a 5 second transition, if any light in the room is on. A room that is off stays off. A scene picked by hand stays until the next `At` time. If Home Assistant was down at an `At` time, the switch is caught up once it is back.

A scene with only `From` never switches on by itself, but the buttons offer it.

### Label problems

A scene with two `At` or two `From` labels, an unreadable label, or a time outside today (e.g. `At: sunrise-9h`) is left out for the day and shows up under *Settings → Repairs*. The issue goes away once the labels are fixed.

## Actions

### `scene_cycle.cycle`

One press of a scene button for an area.

| Field | Default | |
|---|---|---|
| `area` | | The area whose scenes to cycle. |
| `mode` | `all` | `all`: the scheduled scene valid now (if any), then the normal scenes. `scheduled`: all scheduled scenes, starting with the one valid now (or the earliest), and the normal scenes if the room has none. `normal`: only the normal scenes. |
| `allow_off` | `true` | `true`: a press after the 10 seconds switches the room off (Hue style). `false`: the button never switches off; a press after the 10 seconds starts the first scene, or the second if the first is already on. |
| `transition` | `1` | Seconds. |

A press within 10 seconds of the last scene change goes to the next scene. With all lights of the room off, a press starts the first scene. A room without scenes simply switches its lights on or off.

```yaml
# Philips Hue Tap Dial, button 2: scheduled scenes, never off
- action: scene_cycle.cycle
  data:
    area: living_room
    mode: scheduled
    allow_off: false
```

### `scene_cycle.evaluate`

Returns the scene order of an area, or of every area with scenes when `area` is left out:

```yaml
- action: scene_cycle.evaluate
  data:
    area: living_room
  response_variable: scenes
# scenes.scheduled, scenes.current, scenes.auto, scenes.normal, scenes.problems
```

`current` is the scheduled scene valid now, `auto` the one whose `At` time passed last today.

## Development

```sh
pip install pytest-homeassistant-custom-component
pytest
```
