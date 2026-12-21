# Online play

Loom has no network code. A port keeps its game's own netcode, recompiled unchanged with the rest of the game, and
carries it over [open-net](https://github.com/undecuple/open-net): self-hosted rooms, matchmaking and leaderboards
with NAT traversal and an optional relay.

## The Godot add-on

open-net ships a GDExtension for Godot 4 in
[`client/godot`](https://github.com/undecuple/open-net/tree/nightly/client/godot) (MIT). Copy its `addons/open_net/`
into the port's project, and the add-on's classes exist in GDScript:

| Class | What it does |
|---|---|
| `OpenNetClient` | The lobby: rooms, room and member data, messages, invites, scores and sign-in |
| `OpenNetRoom` | Game traffic for up to 16 players, direct or through the relay |
| `OpenNetLockstep` | A two-player deterministic game in delay or rollback mode |

Its API guide with GDScript examples is open-net's
[docs/godot.md](https://github.com/undecuple/open-net/blob/nightly/docs/godot.md). The add-on pins the same godot-cpp
commit as Loom's extension build (`7d69bf21`).

## How a port uses it

- **The game's own netcode stays unchanged.** The port's native platform services are where the game's network calls
  reach the add-on; Loom adds nothing between them. There's no new state-sync layer and no rollback added to a recompiled game, because
  recompiled code isn't bit-identical across machines.
- **Online is off until the player turns it on.** A port may preset a server and show it in settings, where the
  player can change it. The add-on opens nothing until the game calls a connect method; see open-net's
  [presetting guide](https://github.com/undecuple/open-net/blob/nightly/docs/godot.md#presetting-the-public-server-online-off-until-the-player-turns-it-on).
