"""Source2RBX: turns Source maps into bundles for the Source2RBX Studio plugin.

Without arguments it opens a window. On the command line:
    python source2rbx.py map.bsp -o map.s2r -c "C:/.../GarrysMod/garrysmod"
"""
import argparse
import sys

from s2r.bundle import Exporter, Options


def main():
    if len(sys.argv) == 1:
        from s2r.app import run
        run()
        return
    ap = argparse.ArgumentParser(description="Convert a Source map (.bsp, .vmf, .gma) for Roblox.")
    ap.add_argument("map")
    ap.add_argument("-o", "--out")
    ap.add_argument("-c", "--content", action="append", default=[], help="game folder, content folder, .vpk or .gma")
    ap.add_argument("--scale", type=float, default=Options.scale, help="studs per Source unit")
    ap.add_argument("--texture-size", type=int, default=Options.texture_size, choices=(256, 512, 1024))
    ap.add_argument("--sky", choices=("scale", "skip"), default="scale", help="what to do with the 3D skybox")
    ap.add_argument("--collision-tolerance", type=float, default=Options.collision_tolerance,
                    help="studs; higher means fewer collision parts")
    ap.add_argument("--no-colliders", action="store_true")
    ap.add_argument("--no-clips", action="store_true")
    ap.add_argument("--no-props", action="store_true")
    ap.add_argument("--no-lights", action="store_true")
    ap.add_argument("--no-normals", action="store_true")
    ap.add_argument("--no-water", action="store_true")
    a = ap.parse_args()
    o = Options()
    o.scale, o.texture_size, o.sky = a.scale, a.texture_size, a.sky
    o.collision_tolerance = a.collision_tolerance
    o.colliders, o.clips, o.props = not a.no_colliders, not a.no_clips, not a.no_props
    o.lights, o.water = not a.no_lights, not a.no_water
    o.normals = not a.no_normals
    out = a.out or a.map.rsplit(".", 1)[0] + ".s2r"
    try:
        Exporter(o).run(a.map, a.content, out)
    except (ValueError, OSError) as err:
        sys.exit("Failed: %s" % err)


if __name__ == "__main__":
    main()
