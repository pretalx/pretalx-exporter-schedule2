from django.contrib import messages
from django.utils.translation import gettext_lazy as _
from django.views.generic import FormView

from pretalx.common.views.mixins import PermissionRequired

from .forms import Schedule2SettingsForm


class Schedule2SettingsView(PermissionRequired, FormView):
    permission_required = "event.update_event"
    template_name = "pretalx_exporter_schedule2/settings.html"
    form_class = Schedule2SettingsForm

    def get_success_url(self):
        return self.request.path

    def get_object(self):
        return self.request.event

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["event"] = self.request.event
        return kwargs

    def form_valid(self, form):
        form.save()
        messages.success(self.request, _("The Schedule2 settings were updated."))
        return super().form_valid(form)
