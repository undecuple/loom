# pack/geometry: transforms for converters

`geometry.cpp` is a small C ABI for build-time converters (loaded through ctypes, or compiled in):

- `place(m, in, out, count)`: applies a column-major 3x4 affine transform to `count` points (doubles, Z-up) and
  writes Godot's Y-up floats (`x, z, -y`). It refuses null pointers, a count whose span can't be represented, and any
  non-finite result.
- `compose(parent, child, result)`: composes two 3x4 transforms before the axis change. The child's translation is
  a point and its first three columns are directions. Non-finite results are refused.

```sh
pack/geometry/test/run_test.sh       # clang, -Wall -Wextra -Werror -ffp-contract=off; also the flake's geometry check
```

The test checks a composed parent and child, the axis change with sentinels around the output, an empty batch, null
arguments, an unrepresentable span, overflow and NaN. It also loads the shared library through ctypes.

**Origin:** kz2-godot `geometry.cpp` and `ci/geometry_test.cpp` at a9a053e, unchanged (rc-godot carries the same
copy). Moved under MIT; the ports switch over when they move to this pin.
