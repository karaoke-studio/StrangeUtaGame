"""兼容打轴模块原有的导入路径，使用前端共用的任务运行器。"""

from strange_uta_game.frontend.task_runner import (
    TaskRelay,
    running_tasks,
    shutdown,
    start_task,
)

__all__ = ["TaskRelay", "running_tasks", "shutdown", "start_task"]
