"""Fixed order also defines priority when extensions compete for a reply."""

from .base import ReplyPlugin

BUILTINS = ("material_forward", "gif_reply")


def load(plugin_id: str) -> ReplyPlugin:
    if plugin_id == "material_forward":
        from .material_forward.plugin import MaterialForward

        return MaterialForward()
    if plugin_id == "gif_reply":
        from .gif_reply.plugin import GifReply

        return GifReply()
    raise ValueError("未知回复插件")
