// A C++ source in the same library, called from C: the template mixes both languages.
#include <array>
#include <numeric>

extern "C" int probe_answer(void) {
  constexpr std::array<int, 3> parts{20, 20, 2};
  return std::accumulate(parts.begin(), parts.end(), 0);
}
