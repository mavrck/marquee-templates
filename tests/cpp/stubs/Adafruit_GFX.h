// Just enough of Adafruit_GFX.h to compile the generated code on a desktop computer.
// The real fonts and gfxfont.h come from the Adafruit GFX library itself.
#pragma once

#include <stdint.h>

#ifndef PROGMEM
#define PROGMEM
#endif

#include "gfxfont.h"

class GFXcanvas16 {
 public:
  GFXcanvas16(uint16_t w, uint16_t h) : w_(w), h_(h) {}
  int16_t width() const { return w_; }
  int16_t height() const { return h_; }

 private:
  uint16_t w_, h_;
};
