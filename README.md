# Source2RBLX
Imports Source maps (`.bsp`, `.vmf`, or a Garry's Mod `.gma`) into Roblox Studio.

## 1. Export

1. Run `exporter/Start exporter.bat`. It needs Python 3.9 or newer and installs numpy, pillow and zstandard on the first run.
2. Choose the map, then select every game it takes content from. Garry's Mod is selected for you on workshop maps. Some maps need Counter-Strike: Source as well.
3. Press Export. You get a `.s2r` bundle, split into parts if it is over 90 MB.

The log lists each texture and model that was not found. Add the game or addon that has them and export again.

## 2. Import

1. Copy `plugin/Source2RBX.lua` to `%LOCALAPPDATA%\Roblox\Plugins` and restart Studio.
2. Open Plugins > Source Map Importer and choose the bundle (select all parts together).
3. **Preview** builds the map without uploading. A preview is never saved with the place.
4. Check every review page, and click anything that breaks Roblox rules to leave it out.
5. In Studio Settings, turn on **Allow Local Plugins To Create Assets**. Uploads need it.
6. **Upload and import** uploads to your account, or to a group if you enter its ID. If it stops, run it again: finished uploads are reused.

## What you get

- **Parts**: boxes, ramps and roofs as normal Parts and WedgeParts with the map's textures. Edit them like any part.
- **World**: meshes, only for curves, terrain and shapes that parts cannot make.
- **Props**: the map's models.
- **Collision** and **Clips**: invisible parts behind the meshes. They are locked, so they do not get in the way when you select things.

## Options

- **Studs per unit** 0.075 makes a 72 unit player 5.4 studs tall.
- **Collision tolerance** is how far, in studs, collision may differ from what you see. Raise it for fewer parts, or set 0 for exact.

## Limits

- Source 1 maps only: no Half-Life 1 or CS2 maps.
- Lighting uses real Roblox lights set from the map: sun, ambient, fog, sky and lamps. Baked lightmaps are not used.
- Not imported: sounds, scripts, ropes, particles, and moving grass.
- In a preview, meshes cast no shadows and the default sky stays. Roblox only does both for uploaded assets.
- The 40 largest ground patches that blend two textures get a baked picture. Smaller ones get a hard edge.
- Player clips also stop raycasts. Exclude the `Clips` folder in weapon raycasts.
- Automatic shape to mesh conversion can connect 2 unrelated walls together, which needs a quick manual fix in studio

Ask the map's author before you publish a port. Game textures and models belong to their owners.
Inspired by [khaki](https://www.youtube.com/watch?v=W2lzFy4yHP8)
