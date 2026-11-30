# PySAS Workbench 0.4.0-preview.43

Graph launches stay on the canvas. Finished branches can be retried while other branches from the same graph continue running.

Download **PySAS-Workbench-Python-0.4.0-preview.43.zip**, extract it completely and open **START_PYSAS.bat**. SAS execution uses your configured Windows Enterprise Guide and Python 3.10 or later.

- A click selects a card, and **Open graph** opens its inner canvas. A loading indicator names the graph being opened or copied and shows JSON restore progress.
- **Run graph** and **Run selected** show **Preparing run** on the submitted cards, followed by pending, running and result states. Inspect latest run opens the details from the canvas.
- To retry a branch, select its finished or failed cards and use **Run selected**. Include blocked downstream cards you want to retry too. The new attempt has its own result and logs. Preparing, queued, running and stopping tasks stay protected from duplicate submission.
- **Arrows** move focus. **Space** adds or removes the focused card from the selection. **Ctrl + arrows** moves cards and **Alt + arrows** pans. **Escape** clears selection. **Alt + Backspace** returns to the parent graph. Press **Alt**, then **F**, for File and its shortcuts.

Browser checks used a simulated SAS runner to confirm card selection, nested navigation, preparation feedback and retry while a sibling branch was still running. The release checks also cover the worker handoff on Windows, macOS and Linux. Live SAS execution requires the target Windows setup.

[Graph guide](https://github.com/daniel-vital-de-alcantara/pysas-toolkit/blob/v0.4.0-preview.43/docs/graph-runner.md)
