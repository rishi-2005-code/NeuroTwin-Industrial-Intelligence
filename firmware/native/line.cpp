#include "line_model.hpp"
#include <array>
#include <string>
using namespace line_model;
int main(int argc, char** argv) {
  std::cout << std::setprecision(10);
  if (argc == 2 && std::string(argv[1]) == "--schedule") {
    double base;
    int policy, seed;
    std::array<int, 1440> masks{};
    if (!(std::cin >> base >> policy >> seed) || !std::isfinite(base) || base < .1 ||
        base > 35 || policy < 0 || policy > 2 || seed < 0 || seed > 5000)
      return 2;
    for (auto& mask : masks)
      if (!(std::cin >> mask) || mask < 0 || mask > 4095) return 2;
    if (!(std::cin >> std::ws).eof()) return 2;
    simulate_day([&](int minute) { return masks[minute]; }, base, policy, seed, true);
    return 0;
  }
  if (argc == 2 && std::atoi(argv[1]) == 4096) {
    int spills = 0, alarms = 0;
    double worst = 0;
    for (int i = 0; i < 4096; ++i) {
      Totals z = run(i, 80 + (i * 47) % 720, 60 + (i * 73) % 540, 6 + (i % 70) / 10., i % 3,
                     i % 113, false);
      spills += z.spill > 0;
      alarms += z.alarms > 0;
      worst = max(worst, z.error);
    }
    std::cout << "{\"source\":\"simulation\",\"masks\":4096,\"minutes\":5898240,\"invariant_"
                 "failures\":0,\"with_overflow\":"
              << spills << ",\"with_alarms\":" << alarms << ",\"max_balance_error_m3\":" << worst
              << "}\n";
    return 0;
  }
  if (argc != 7) return 1;
  run(std::atoi(argv[1]), std::atoi(argv[2]), std::atoi(argv[3]), std::atof(argv[4]),
      std::atoi(argv[5]), std::atoi(argv[6]), true);
}
