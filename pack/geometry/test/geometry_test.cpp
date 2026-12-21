#include <array>
#include <cstdio>
#include <cstdlib>
#include <limits>

extern "C" bool place(const double*, const double*, float*, size_t);
extern "C" bool compose(const double*, const double*, double*);

static void check(bool ok, const char* label) {
    if (!ok) {
        std::fprintf(stderr, "FAIL %s\n", label);
        std::exit(1);
    }
}

int main() {
    using Matrix = std::array<double, 12>;
    // Quarter turn about Z, then translation. Child scales and translates.
    Matrix parent{0,1,0, -1,0,0, 0,0,1, 10,20,30};
    Matrix child{2,0,0, 0,3,0, 0,0,4, 1,2,3};
    Matrix combined{};
    check(compose(parent.data(), child.data(), combined.data()), "compose");
    check(combined == Matrix{0,2,0, -3,0,0, 0,0,4, 8,21,33}, "parent times child");
    const double points[]{0,0,0, 1,-2,3};
    std::array<float, 8> out{42,0,0,0,0,0,0,43};
    check(place(combined.data(), points, out.data()+1, 2), "two points");
    check(out == std::array<float,8>{42,8,33,-21,14,45,-23,43}, "axes and sentinels");
    check(place(parent.data(), points, out.data(), 0) && out[0]==42, "empty batch");
    check(!place(nullptr, points, out.data(), 1) &&
          !place(parent.data(), nullptr, out.data(), 1) &&
          !place(parent.data(), points, nullptr, 1), "null placement arguments");
    check(!compose(nullptr, child.data(), combined.data()) &&
          !compose(parent.data(), nullptr, combined.data()) &&
          !compose(parent.data(), child.data(), nullptr), "null composition arguments");
    check(!place(parent.data(), points, out.data(), std::numeric_limits<size_t>::max()),
          "unrepresentable coordinate span");
    const double huge[]{std::numeric_limits<double>::max(), 0, 0};
    check(!place(combined.data(), huge, out.data(), 1), "transform overflow");
    const double bad[]{0, std::numeric_limits<double>::quiet_NaN(), 0};
    check(!place(parent.data(), bad, out.data(), 1), "nonfinite point");
    child[11] = std::numeric_limits<double>::infinity();
    check(!compose(parent.data(), child.data(), combined.data()), "nonfinite transform");
    std::puts("Geometry transform checks passed");
}
