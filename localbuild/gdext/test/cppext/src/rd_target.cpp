#include "rd_target.h"

#include <godot_cpp/classes/rd_texture_format.hpp>
#include <godot_cpp/classes/rd_texture_view.hpp>
#include <godot_cpp/classes/rendering_device.hpp>
#include <godot_cpp/classes/rendering_server.hpp>
#include <godot_cpp/core/class_db.hpp>

using namespace godot;

void PortRdTarget::_bind_methods() {
  ClassDB::bind_method(D_METHOD("set_clear_color", "color"), &PortRdTarget::set_clear_color);
  ClassDB::bind_method(D_METHOD("get_clear_color"), &PortRdTarget::get_clear_color);
  ClassDB::bind_method(D_METHOD("present"), &PortRdTarget::present);
  ClassDB::bind_method(D_METHOD("get_texture"), &PortRdTarget::get_texture);
  ClassDB::bind_method(D_METHOD("get_presented"), &PortRdTarget::get_presented);
  ClassDB::bind_method(D_METHOD("get_rejected"), &PortRdTarget::get_rejected);
  ADD_PROPERTY(PropertyInfo(Variant::COLOR, "clear_color"), "set_clear_color", "get_clear_color");
}

PortRdTarget::~PortRdTarget() {
  RenderingDevice *rd = RenderingServer::get_singleton()->get_rendering_device();
  if (rd && target.is_valid()) rd->free_rid(target);
}

bool PortRdTarget::present() {
  RenderingDevice *rd = RenderingServer::get_singleton()->get_rendering_device();
  if (!rd) {
    rejected++;
    return false;
  }
  if (!target.is_valid()) {
    Ref<RDTextureFormat> format;
    format.instantiate();
    format->set_width(64);
    format->set_height(32);
    format->set_format(RenderingDevice::DATA_FORMAT_R8G8B8A8_UNORM);
    format->set_usage_bits(RenderingDevice::TEXTURE_USAGE_SAMPLING_BIT | RenderingDevice::TEXTURE_USAGE_CAN_COPY_TO_BIT);
    Ref<RDTextureView> view;
    view.instantiate();
    target = rd->texture_create(format, view);
    if (!target.is_valid()) {
      rejected++;
      return false;
    }
    texture.instantiate();
    texture->set_texture_rd_rid(target);
  }
  if (rd->texture_clear(target, clear_color, 0, 1, 0, 1) != OK) {
    rejected++;
    return false;
  }
  presented++;
  return true;
}
