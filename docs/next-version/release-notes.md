# PySAS Workbench 0.4.0-preview.45

Download **PySAS-Workbench-Python-0.4.0-preview.45.zip**, extract it completely and open **START_PYSAS.bat**. SAS execution uses your configured Windows Enterprise Guide and Python 3.10 or later.

- **File → Open JSON…** and **Save JSON…** work with graph files on disk. **Save portable copy…** embeds the SAS and EGP files. Existing JSON files in `settings/graphs` still open from disk. Runs keep a graph snapshot next to their logs.
- **Inspect** on a task or nested graph card opens that card’s own results, including Copy file, Open folder and its child inspectors.
- **Continue graph** carries forward successful tasks and their outputs, retries unfinished work in dependency order, and adds the earlier elapsed time. It can continue a failed nested branch while an independent branch is running. Each continuation has a consolidated log and a link to the previous attempt. Unfinished cards reread available linked SAS files. A branch’s completed summary appears after its consolidated log is ready.

[Graph guide](https://github.com/daniel-vital-de-alcantara/pysas-toolkit/blob/v0.4.0-preview.45/docs/graph-runner.md)
