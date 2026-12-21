#include <cmath>
#include <cstddef>
#include <cstdint>

// Column-major 3x4 affine transform. Input Z-up, output Godot Y-up.
// Caller owns 12 doubles, 3*count doubles and 3*count floats respectively.
extern "C" bool place(const double* m, const double* in, float* out, size_t count) {
    if (!m || !in || !out || count > PTRDIFF_MAX / (3 * sizeof(double))) return false;
    for (size_t i = 0; i < count; ++i, in += 3, out += 3) {
        auto component = [&](int j) {
            return static_cast<float>(in[0]*m[j] + in[1]*m[3+j] + in[2]*m[6+j] + m[9+j]);
        };
        out[0] = component(0);
        out[1] = component(2);
        out[2] = -component(1);
        for (int j = 0; j < 3; ++j)
            if (!std::isfinite(out[j])) return false;
    }
    return true;
}

// Compose transforms before converting axes. The child translation is a point,
// while the first three columns are directions.
extern "C" bool compose(const double* parent, const double* child, double* result) {
    if (!parent || !child || !result) return false;
    for (int column = 0; column < 4; ++column) {
        const double* v = child + 3 * column;
        for (int j = 0; j < 3; ++j) {
            double x = parent[j]*v[0] + parent[3+j]*v[1] + parent[6+j]*v[2];
            if (column == 3) x += parent[9+j];
            if (!std::isfinite(x)) return false;
            result[3*column + j] = x;
        }
    }
    return true;
}
