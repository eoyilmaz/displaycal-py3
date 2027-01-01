"""Temporary, generates a B2A table in the packaged app."""
import multiprocessing as mp

mp.freeze_support()
from displaycal.main import main  # noqa: E402

if mp.current_process().name != "MainProcess":
    main()
elif __name__ == "__main__":
    import io
    import os
    import sys
    import time
    import traceback

    ok = False
    with open(os.environ["T_OUT"], "w", buffering=1, encoding="utf-8") as out:
        try:
            print(sys.version, getattr(sys, "frozen", None), sys.executable, file=out)
            from displaycal import config, localization
            from displaycal.icc_profile import ICCProfile
            from displaycal.worker import Worker

            config.initcfg()
            config.setcfg("argyll.dir", os.environ["T_ARGYLL"])
            config.writecfg()
            localization.init()
            print("flag", config.get_data_path("theme/icons/flags/us.png"), file=out)
            log = io.StringIO()
            start = time.time()
            result = Worker().generate_B2A_from_inverse_table(
                ICCProfile(os.environ["T_PROFILE"]), logfile=log
            )
            ok = result is True
            print(log.getvalue()[-300:], file=out)
            print("RESULT", result, round(time.time() - start, 1), "s", file=out)
        except BaseException:
            traceback.print_exc(file=out)
    os._exit(0 if ok else 1)
