from django.db import models


class Job(models.Model):
    """A launched run, with all that is needed to submit and follow its job."""
    id = models.BigAutoField(primary_key=True)
    experiment_id = models.CharField(max_length=255, unique=True)
    folder = models.TextField()  # of the run on this server
    files = models.JSONField()  # paths of the input files on this server
    outputs = models.JSONField()  # [[name, pattern in the job's folder, whether the job must write it]]
    target = models.CharField(max_length=255)  # login@host
    remote_folder = models.TextField()
    script = models.TextField()
    job_id = models.CharField(max_length=64, default='')
    tried = models.BooleanField(default=False)  # sbatch was called, so a job may exist
    cancel_requested = models.BooleanField(default=False)
    is_open = models.BooleanField(default=True, db_index=True)  # until the run's end is settled
