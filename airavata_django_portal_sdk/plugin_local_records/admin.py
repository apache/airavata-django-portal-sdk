from django import forms
from django.contrib import admin

from . import entries
from .models import Entry


class EntryForm(forms.ModelForm):

    def clean(self):
        cleaned = super().clean()
        if not self.errors:
            try:
                entries.load(Entry(**cleaned))
            except (AttributeError, TypeError, ValueError) as e:
                raise forms.ValidationError(f'This is not a {cleaned["kind"]}: {e}')
        return cleaned


@admin.register(Entry)
class EntryAdmin(admin.ModelAdmin):
    form = EntryForm
    list_display = ('entry_id', 'kind')
    list_filter = ('kind',)
