from pathlib import Path
import runpy
import unreal

content = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_content_dir()))
tool = content / "Infrastructure" / "Local" / "Editor" / "railway_live.py"
if tool.is_file():
    runpy.run_path(str(tool), run_name="__main__")
