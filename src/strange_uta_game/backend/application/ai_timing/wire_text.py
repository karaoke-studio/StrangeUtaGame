"""子进程保留可读的原消息，同时让宿主按当前界面语言格式化进度与错误。"""

from strange_uta_game.messages import ui_text


class _WorkerText(str):
    """普通字符串仍兼容旧消费者，额外保存翻译前的模板和参数。"""

    def __new__(cls, source: str, values: dict):
        """保留可直接打印的原消息，以及可以独立传输的模板参数。"""
        text = super().__new__(cls, ui_text(source).format(**values))
        text.source = source
        text.values = values
        return text


def worker_text(source: str, **values) -> str:
    """单独保留数值的精度和格式，路径、歌词和第三方错误作为原始参数传递。"""
    values = {
        key: value if isinstance(value, (str, int, float)) else str(value)
        for key, value in values.items()
    }
    return _WorkerText(source, values)


def encode_worker_message(packet: dict) -> dict:
    """旧版宿主仍读取 message，新版宿主还可读取模板信息。"""
    message = packet.get("message")
    if isinstance(message, BaseException):
        message = message.args[0] if len(message.args) == 1 else str(message)
        packet["message"] = str(message)
    if isinstance(message, _WorkerText):
        packet["i18n"] = {"source": message.source, "values": message.values}
    return packet


def render_worker_message(packet: dict) -> str:
    """在主进程翻译；兼容旧 worker 的纯文本以及无法识别的新消息。"""
    original = str(packet.get("message", ""))
    details = packet.get("i18n")
    if not isinstance(details, dict):
        return ui_text(original)
    source, values = details.get("source"), details.get("values")
    if not isinstance(source, str) or not isinstance(values, dict):
        return original
    template = ui_text(source)
    if template == source:
        return original
    try:
        return template.format(**values)
    except (KeyError, TypeError, ValueError, IndexError):
        return original
