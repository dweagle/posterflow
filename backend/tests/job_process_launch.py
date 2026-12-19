"""Starts the job runner the way the app does, with the tests' stand-in jobs listed beside the real ones."""
import os
import sys

import core.job_queue as queue_module
import core.job_runner as runner
from tests import job_process_jobs

if __name__ == "__main__":
    queue_module.RUNNERS = queue_module.RUNNERS | {f"{job.__module__}:{job.__name__}" for job in job_process_jobs.JOBS}
    if os.environ.get("LEFTOVER_THREAD_SECONDS"):
        runner.LEFTOVER_THREAD_SECONDS = float(os.environ["LEFTOVER_THREAD_SECONDS"])
    sys.exit(runner.main(sys.argv[1:]))
