// A native render target on Godot's main RenderingDevice, shown through Texture2DRD: the path a route B port's
// renderer takes (draw into a target on the main device, hand it to Godot). present() clears the target to
// clear_color each frame; the counters say how many frames were presented and how many were refused (no device).
#pragma once

#include <godot_cpp/classes/node.hpp>
#include <godot_cpp/classes/texture2drd.hpp>
#include <godot_cpp/variant/color.hpp>
#include <godot_cpp/variant/rid.hpp>

class PortRdTarget : public godot::Node {
  GDCLASS(PortRdTarget, godot::Node)

  godot::Color clear_color = godot::Color(0.0, 0.0, 0.0, 1.0);
  godot::RID target;
  godot::Ref<godot::Texture2DRD> texture;
  int presented = 0;
  int rejected = 0;

 protected:
  static void _bind_methods();

 public:
  ~PortRdTarget();
  void set_clear_color(const godot::Color &color) { clear_color = color; }
  godot::Color get_clear_color() const { return clear_color; }
  bool present();
  godot::Ref<godot::Texture2DRD> get_texture() const { return texture; }
  int get_presented() const { return presented; }
  int get_rejected() const { return rejected; }
};
