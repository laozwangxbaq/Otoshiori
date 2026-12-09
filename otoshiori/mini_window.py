"""Compatibility re-export of DesktopFloatingWidget as MiniFloatingWindow."""

from .floating_widget import DesktopFloatingWidget

MiniFloatingWindow = DesktopFloatingWidget

__all__ = ["DesktopFloatingWidget", "MiniFloatingWindow"]
