"""Persistent Computer Runtime 适配层（任务书 §6）。

注意：包级导入保持惰性，避免 ``sandbox.runtime`` 与 ``computer_runtime`` 循环依赖。
"""

__all__ = ["ComputerRuntimeFacade", "get_computer_facade"]


def __getattr__(name: str):
    if name in __all__:
        from .facade import ComputerRuntimeFacade, get_computer_facade

        return {
            "ComputerRuntimeFacade": ComputerRuntimeFacade,
            "get_computer_facade": get_computer_facade,
        }[name]
    raise AttributeError(name)
