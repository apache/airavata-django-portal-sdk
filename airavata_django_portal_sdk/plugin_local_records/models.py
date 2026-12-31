from django.db import models


class Project(models.Model):
    project_id = models.CharField(max_length=255, primary_key=True)
    owner = models.CharField(max_length=255, db_index=True)
    name = models.CharField(max_length=255)
    description = models.TextField(null=True)
    creation_time = models.BigIntegerField()


class Run(models.Model):
    """An experiment. The columns are the truth for what they hold; data has the rest."""
    experiment_id = models.CharField(max_length=255, primary_key=True)
    owner = models.CharField(max_length=255, db_index=True)
    project = models.ForeignKey(Project, models.CASCADE)
    name = models.CharField(max_length=255)
    description = models.TextField(null=True)
    application = models.CharField(max_length=255)
    cluster = models.CharField(max_length=255)
    creation_time = models.BigIntegerField(db_index=True)
    state = models.CharField(max_length=32, default='CREATED')  # a name of Airavata's ExperimentState
    state_time = models.BigIntegerField()
    job_id = models.CharField(max_length=64, default='')
    error = models.TextField(default='')
    data = models.JSONField()  # Airavata's ExperimentModel


class Entry(models.Model):
    """What administrators maintain. Clusters and resource profiles are edited in /djadmin."""
    class Kind(models.TextChoices):
        MODULE = 'module', 'Application'
        INTERFACE = 'interface', 'Application interface'
        DEPLOYMENT = 'deployment', 'Application deployment'
        CLUSTER = 'cluster', 'Cluster'
        PROFILE = 'profile', 'Group resource profile'

    entry_id = models.CharField(max_length=255, primary_key=True)
    kind = models.CharField(max_length=16, choices=Kind.choices, db_index=True)
    data = models.JSONField()  # Airavata's object, which entries.py names for each kind

    class Meta:
        verbose_name_plural = 'entries'
