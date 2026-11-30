#pragma once
#include <stdint.h>

// 入力と通信を分離する。評価が揃った後は送信確認まで変更しない。
class RatingSession {
public:
  uint8_t mode = 0; // 0: C 快適度、1: T 温冷感、2: L 明るさ感
  uint8_t scores[3] = {0, 0, 0};
  bool started = false;
  uint32_t startedAt = 0;

  bool complete() const { return scores[0] && scores[1] && scores[2]; }
  void nextMode() { if (!complete()) mode = (mode + 1) % 3; }
  void score(uint8_t value, uint32_t now) {
    if (complete() || value < 1 || value > 5) return;
    if (!started) { started = true; startedAt = now; }
    scores[mode] = value;
  }
  bool expire(uint32_t now) {
    if (started && !complete() && uint32_t(now - startedAt) >= 120000UL) {
      reset(); return true;
    }
    return false;
  }
  void reset() {
    mode = 0;
    for (uint8_t i = 0; i < 3; ++i) scores[i] = 0;
    started = false;
    startedAt = 0;
  }
};

class DebouncedButton {
public:
  bool rawHigh = true, stableHigh = true;
  uint32_t changedAt = 0;
  bool update(bool high, uint32_t now) {
    if (high != rawHigh) { rawHigh = high; changedAt = now; }
    if (rawHigh != stableHigh && uint32_t(now - changedAt) >= 40) {
      stableHigh = rawHigh;
      return !stableHigh;
    }
    return false;
  }
};
