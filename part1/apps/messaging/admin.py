from django.contrib import admin

from .models import Campaign, CampaignDelivery, Contact, InboundMessage, WhatsAppLine


@admin.register(WhatsAppLine)
class WhatsAppLineAdmin(admin.ModelAdmin):
    list_display = ("name", "state", "sent_today", "budget_day", "last_sent_at", "restricted_until")
    list_filter = ("state", "budget_day")
    search_fields = ("name",)


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ("ruc", "company_name", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("ruc", "company_name")


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    list_display = ("name", "created_at")
    search_fields = ("name",)


@admin.register(CampaignDelivery)
class CampaignDeliveryAdmin(admin.ModelAdmin):
    list_display = ("campaign", "contact", "line", "status", "sent_at")
    list_filter = ("status", "campaign")


@admin.register(InboundMessage)
class InboundMessageAdmin(admin.ModelAdmin):
    list_display = ("message_id", "line", "classification", "received_at")
    list_filter = ("classification", "line")
