#!/usr/bin/env python3
"""Make one disk of a libvirt domain the boot disk (per-device boot order).

Reads the domain XML on stdin and writes it to stdout with:
- the legacy <os><boot dev=.../> elements removed (libvirt refuses them together
  with per-device boot order),
- boot order cleared on every device, then <boot order='1'/> on the disk whose
  source file is the given path.

Usage: virsh dumpxml --inactive VM | set-boot-disk.py /path/system.qcow2 > new.xml
"""

import sys
import xml.etree.ElementTree as ET


def set_boot_disk(xml_text: str, disk_path: str) -> str:
    root = ET.fromstring(xml_text)
    os_el = root.find("os")
    if os_el is not None:
        for boot in os_el.findall("boot"):
            os_el.remove(boot)
    devices = root.find("devices")
    target_disk = None
    for device in list(devices):
        for boot in device.findall("boot"):
            device.remove(boot)
        source = device.find("source")
        if device.tag == "disk" and source is not None and source.get("file") == disk_path:
            target_disk = device
    if target_disk is None:
        raise SystemExit(f"no disk with source file {disk_path}")
    boot = ET.Element("boot", {"order": "1"})
    # libvirt expects <boot> after <target>; position does not matter to it, but keep tidy.
    children = list(target_disk)
    index = next((i + 1 for i, c in enumerate(children) if c.tag == "target"), len(children))
    target_disk.insert(index, boot)
    return ET.tostring(root, encoding="unicode")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.stdout.write(set_boot_disk(sys.stdin.read(), sys.argv[1]))
