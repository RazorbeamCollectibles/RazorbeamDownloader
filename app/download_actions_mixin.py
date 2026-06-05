from dependency_actions_mixin import DependencyActionsMixin
from download_list_mixin import DownloadListMixin
from queue_actions_mixin import QueueActionsMixin
from site_dialogs_mixin import SiteDialogsMixin


class DownloadActionsMixin(
    DependencyActionsMixin,
    DownloadListMixin,
    QueueActionsMixin,
    SiteDialogsMixin,
):
    pass
