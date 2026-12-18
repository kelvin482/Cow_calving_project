import shutil
from datetime import timedelta
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from communications.models import ConversationThread, Notification
from users.models import Profile, Role

from .models import (
    Cow,
    InseminationRequest,
    MilkRecord,
    ReproductiveEvent,
    ServiceProviderMessage,
)


class FarmersDashboardViewTests(TestCase):
    def setUp(self):
        self.media_root = Path("c:/Users/PC/OneDrive/Documents/DIGITAL FARM/.test_media")
        shutil.rmtree(self.media_root, ignore_errors=True)
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.override = override_settings(MEDIA_ROOT=self.media_root)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(lambda: shutil.rmtree(self.media_root, ignore_errors=True))

        self.role, _ = Role.objects.get_or_create(
            slug="farmer",
            defaults={
                "name": "Farmer",
                "dashboard_namespace": "farmers_dashboard",
                "default_path": "/farmers/",
            },
        )
        self.user = User.objects.create_user(
            username="farmer-user",
            email="farmer@example.com",
            password="StrongPass123!",
            first_name="John",
        )

    def _login_farmer(self):
        Profile.objects.create(user=self.user, role=self.role)
        self.client.force_login(self.user)

    def _create_cow(self, **overrides):
        defaults = {
            "owner": self.user,
            "cow_number": "COW-001",
            "name": "Daisy",
            "breed": Cow.BREED_FRIESIAN,
            "reproductive_status": Cow.REPRODUCTIVE_STATUS_NEAR_CALVING,
            "is_pregnant": True,
            "expected_calving_date": timezone.localdate() + timedelta(days=10),
            "tracking_stage": Cow.STAGE_NEARING_CALVING,
        }
        defaults.update(overrides)
        return Cow.objects.create(**defaults)

    def test_farmer_dashboard_requires_login(self):
        response = self.client.get(reverse("farmers_dashboard:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_dashboard_shows_empty_state_without_cows(self):
        self._login_farmer()

        response = self.client.get(reverse("farmers_dashboard:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Farm overview")
        self.assertContains(response, "What needs your attention?")
        self.assertContains(response, "Cows to check")
        self.assertContains(response, "Next follow-up dates")
        self.assertContains(response, "No cows registered yet")
        self.assertContains(response, "Add a cow")
        self.assertContains(response, "Record milk")
        self.assertContains(response, "Total herd")

    def test_dashboard_alert_count_includes_each_alert_category(self):
        self._login_farmer()
        self._create_cow(name="Daisy", needs_attention=True)
        self._create_cow(
            name="Bella",
            cow_number="COW-002",
            needs_attention=False,
            expected_calving_date=timezone.localdate() + timedelta(days=12),
        )

        response = self.client.get(reverse("farmers_dashboard:dashboard"))

        self.assertEqual(response.status_code, 200)
        alert_card = next(
            card for card in response.context["summary_cards"]
            if card["label"] == "Active alerts"
        )
        self.assertEqual(alert_card["value"], "2")

    def test_active_labor_cow_appears_first_as_a_high_priority_alert(self):
        self._login_farmer()
        active_cow = self._create_cow(
            name="Malaika",
            tracking_stage=Cow.STAGE_ACTIVE_LABOR,
            needs_attention=False,
            expected_calving_date=timezone.localdate(),
        )
        self._create_cow(
            name="Amani",
            cow_number="COW-002",
            needs_attention=True,
        )

        response = self.client.get(reverse("farmers_dashboard:alerts"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cow_alerts"][0], active_cow)
        self.assertContains(response, "Check now")
        self.assertContains(response, "Labour is marked as active.")
        self.assertEqual(response.context["alert_counts"]["all"], 2)

    def test_alert_list_shows_issue_summary_without_cow_profile_details(self):
        self._login_farmer()
        cow = self._create_cow(
            cow_number="TAG-742",
            needs_attention=True,
            attention_reason="Eating less than usual.",
            notes="Long farm history belongs on the cow record.",
        )

        response = self.client.get(reverse("farmers_dashboard:alerts"))

        self.assertContains(response, cow.name)
        self.assertContains(response, "Eating less than usual.")
        self.assertContains(response, "Open cow")
        self.assertNotContains(response, "TAG-742")
        self.assertNotContains(response, "Long farm history belongs")

    def test_attention_alert_without_a_reason_uses_plain_fallback(self):
        self._login_farmer()
        cow = self._create_cow(needs_attention=True, attention_reason="")

        response = self.client.get(reverse("farmers_dashboard:alerts"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "General check needed.")
        self.assertContains(response, cow.name)

    def test_alert_demo_command_is_repeatable_and_only_seeds_selected_farmer(self):
        self._login_farmer()
        other_farmer = User.objects.create_user(
            username="other-farmer",
            email="other@example.com",
            password="StrongPass123!",
        )
        Profile.objects.create(user=other_farmer, role=self.role)

        call_command("seed_alert_demo", username=self.user.username)
        call_command("seed_alert_demo", username=self.user.username)

        demo_cows = Cow.objects.filter(owner=self.user, cow_number__startswith="DEMO-ALERT-")
        self.assertEqual(demo_cows.count(), 4)
        self.assertEqual(
            Cow.objects.filter(owner=other_farmer, cow_number__startswith="DEMO-ALERT-").count(),
            0,
        )
        self.assertEqual(
            demo_cows.filter(tracking_stage=Cow.STAGE_ACTIVE_LABOR).count(),
            1,
        )
        self.assertEqual(
            demo_cows.get(cow_number="DEMO-ALERT-001").attention_reason,
            "Eating less than usual.",
        )

        response = self.client.get(reverse("farmers_dashboard:alerts"))
        self.assertEqual(response.context["alert_counts"]["all"], 3)
        self.assertContains(response, "Zuri")
        self.assertContains(response, "Eating less than usual.")
        self.assertContains(response, "Expected to calve in 7 days.")
        self.assertNotContains(response, "Malaika")

    def test_alert_demo_command_rejects_non_farmer_accounts(self):
        veterinary_role, _ = Role.objects.get_or_create(
            slug="veterinary",
            defaults={"name": "Veterinary"},
        )
        vet = User.objects.create_user(
            username="vet-user",
            email="vet@example.com",
            password="StrongPass123!",
        )
        Profile.objects.create(user=vet, role=veterinary_role)

        with self.assertRaises(CommandError):
            call_command("seed_alert_demo", username=vet.username)

        self.assertFalse(Cow.objects.filter(owner=vet).exists())

    def test_register_page_uses_streamlined_sections(self):
        self._login_farmer()

        response = self.client.get(reverse("farmers_dashboard:cow_register"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Register new cow")
        self.assertContains(response, "Cow number / ear tag")
        self.assertContains(response, "Starting status")
        self.assertContains(response, "Photo and notes")

    def test_register_cow_creates_record_and_redirects_to_tracking(self):
        self._login_farmer()

        response = self.client.post(
            reverse("farmers_dashboard:cow_register"),
            data={
                "cow_number": "COW-009",
                "name": "Bella",
                "breed": Cow.BREED_AYRSHIRE,
                "date_of_birth": "2023-02-14",
                "reproductive_status": Cow.REPRODUCTIVE_STATUS_PREGNANCY_CONFIRMED,
                "pregnancy_confirmation_date": "2025-12-20",
                "expected_calving_date": (timezone.localdate() + timedelta(days=8)).isoformat(),
                "is_lactating": "",
                "notes": "First pregnancy for this cow.",
                "photo": SimpleUploadedFile(
                    "bella.png",
                    b"fake-image-content",
                    content_type="image/png",
                ),
            },
            follow=False,
        )

        cow = Cow.objects.get()
        self.assertRedirects(
            response,
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(cow.owner, self.user)
        self.assertEqual(cow.cow_number, "COW-009")
        self.assertEqual(cow.reproductive_status, Cow.REPRODUCTIVE_STATUS_PREGNANCY_CONFIRMED)
        self.assertEqual(cow.tracking_stage, Cow.STAGE_PREGNANT)
        self.assertTrue(cow.photo.name)

    def test_register_not_inseminated_cow_creates_insemination_request(self):
        self._login_farmer()

        response = self.client.post(
            reverse("farmers_dashboard:cow_register"),
            data={
                "cow_number": "COW-011",
                "name": "Pendo",
                "breed": Cow.BREED_SAHIWAL,
                "reproductive_status": Cow.REPRODUCTIVE_STATUS_NOT_INSEMINATED,
                "last_heat_date": timezone.localdate().isoformat(),
                "insemination_type": Cow.INSEMINATION_TYPE_ARTIFICIAL,
                "notes": "Needs service support soon.",
            },
            follow=False,
        )

        cow = Cow.objects.get(cow_number="COW-011")
        request_record = InseminationRequest.objects.get(cow=cow)
        self.assertRedirects(
            response,
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(request_record.farmer, self.user)
        self.assertEqual(request_record.status, InseminationRequest.STATUS_PENDING)
        self.assertEqual(
            request_record.service_type,
            Cow.INSEMINATION_TYPE_ARTIFICIAL,
        )

    def test_register_cow_requires_guided_reproductive_fields(self):
        self._login_farmer()

        response = self.client.post(
            reverse("farmers_dashboard:cow_register"),
            data={
                "cow_number": "COW-010",
                "name": "Malaika",
                "breed": Cow.BREED_JERSEY,
                "reproductive_status": Cow.REPRODUCTIVE_STATUS_INSEMINATED,
                "notes": "Waiting for follow-up.",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Add the insemination date to continue with the tracker.")
        self.assertFalse(Cow.objects.filter(cow_number="COW-010").exists())

    def test_farmer_pages_render_registered_cow_content(self):
        self._login_farmer()
        cow = self._create_cow()

        dashboard_response = self.client.get(reverse("farmers_dashboard:dashboard"))
        herd_response = self.client.get(reverse("farmers_dashboard:herd"))
        alerts_response = self.client.get(reverse("farmers_dashboard:alerts"))
        location_response = self.client.get(reverse("farmers_dashboard:location"))
        messages_response = self.client.get(reverse("farmers_dashboard:messages"))
        notifications_response = self.client.get(reverse("farmers_dashboard:notifications"))
        reports_response = self.client.get(reverse("farmers_dashboard:reports"))
        service_response = self.client.get(reverse("farmers_dashboard:service_finder"))

        self.assertContains(dashboard_response, "Farm overview")
        self.assertContains(dashboard_response, "What needs your attention?")
        self.assertContains(dashboard_response, "Cows to check")
        self.assertContains(dashboard_response, "Next follow-up dates")
        self.assertContains(dashboard_response, cow.name)
        self.assertContains(dashboard_response, "Open cow")
        self.assertContains(herd_response, "My cows")
        self.assertContains(herd_response, cow.cow_number)
        self.assertContains(herd_response, "Choose a cow to open her information and records.")
        self.assertContains(herd_response, "Open cow")
        self.assertContains(
            herd_response,
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
        )
        self.assertContains(alerts_response, "Cow alerts")
        self.assertContains(alerts_response, cow.name)
        self.assertContains(location_response, "Set farm location")
        self.assertContains(location_response, "Use my current location")
        self.assertContains(location_response, "Hover preview")
        self.assertContains(location_response, "Pinned point")
        self.assertContains(messages_response, "Messages")
        self.assertContains(notifications_response, "Notifications")
        self.assertContains(reports_response, "Available cows")
        self.assertContains(reports_response, "View report")
        self.assertContains(reports_response, cow.name)
        self.assertContains(service_response, "Available personnel")
        self.assertContains(service_response, "Artificial insemination")

    def test_herd_search_matches_cow_name_and_tag(self):
        self._login_farmer()
        self._create_cow(name="Daisy", cow_number="TAG-001")
        bella = self._create_cow(name="Bella", cow_number="TAG-002")

        response = self.client.get(reverse("farmers_dashboard:herd"), {"q": "tag-002"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["herd_result_count"], 1)
        self.assertContains(response, "Bella")
        self.assertNotContains(response, "Daisy")
        self.assertContains(
            response,
            reverse("farmers_dashboard:cow_tracking", args=[bella.pk]),
        )

    def test_herd_list_paginates_larger_herds(self):
        self._login_farmer()
        for index in range(25):
            self._create_cow(
                name=f"Cow {index:02d}",
                cow_number=f"TAG-{index:03d}",
            )

        first_page = self.client.get(reverse("farmers_dashboard:herd"))
        second_page = self.client.get(reverse("farmers_dashboard:herd"), {"page": 2})

        self.assertEqual(first_page.context["herd_page"].paginator.count, 25)
        self.assertEqual(len(first_page.context["herd_page"].object_list), 24)
        self.assertContains(first_page, "Page 1 of 2")
        self.assertContains(first_page, "Next")
        self.assertEqual(len(second_page.context["herd_page"].object_list), 1)
        self.assertContains(second_page, "Page 2 of 2")

    def test_search_page_renders_empty_state_without_query(self):
        self._login_farmer()

        response = self.client.get(reverse("farmers_dashboard:search"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Search results")
        self.assertContains(response, "Type a cow name, alert keyword, or provider term")

    def test_search_page_finds_matching_cow_and_provider(self):
        self._login_farmer()
        cow = self._create_cow(name="Daisy")

        cow_response = self.client.get(
            reverse("farmers_dashboard:search"),
            {"q": "Daisy"},
        )
        provider_response = self.client.get(
            reverse("farmers_dashboard:search"),
            {"q": "James"},
        )

        self.assertEqual(cow_response.status_code, 200)
        self.assertContains(cow_response, "Daisy")
        self.assertContains(cow_response, reverse("farmers_dashboard:cow_tracking", args=[cow.pk]))
        self.assertEqual(provider_response.status_code, 200)
        self.assertContains(provider_response, "Dr. James Mwangi")
        self.assertContains(provider_response, "Service support")

    def test_service_finder_filters_to_artificial_insemination_personnel(self):
        self._login_farmer()

        response = self.client.get(
            reverse("farmers_dashboard:service_finder"),
            {"service_type": "artificial_insemination"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Available personnel")
        self.assertContains(response, "Artificial insemination")
        self.assertContains(response, "AI technician")
        self.assertNotContains(response, "Dr. James Mwangi")

    def test_service_finder_opens_provider_profile_details(self):
        self._login_farmer()

        response = self.client.get(
            reverse("farmers_dashboard:service_finder"),
            {
                "provider": "veterinary-dr-james-mwangi",
                "panel": "profile",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Provider profile")
        self.assertContains(response, "+254712345678")
        self.assertContains(response, "jmwangi@vetkenya.co.ke")
        self.assertContains(response, "Nairobi and nearby peri-urban farms")
        self.assertContains(response, 'data-profile-toggle', html=False)
        self.assertContains(response, 'data-profile-panel', html=False)

    def test_messages_page_can_open_compose_state_for_selected_provider(self):
        self._login_farmer()

        response = self.client.get(
            reverse("farmers_dashboard:messages"),
            {"provider": "veterinary-dr-james-mwangi"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "New conversation")
        self.assertContains(response, "Dr. James Mwangi")
        self.assertContains(response, "Send the first message here")
        self.assertContains(response, 'name="start_conversation"', html=False)

    def test_service_finder_prioritizes_registered_veterinary_accounts(self):
        self._login_farmer()
        vet_role, _ = Role.objects.get_or_create(
            slug="veterinary",
            defaults={
                "name": "Veterinary",
                "dashboard_namespace": "veterinary_dashboard",
                "default_path": "/veterinary/",
            },
        )
        vet_user = User.objects.create_user(
            username="live-vet",
            email="live-vet@example.com",
            password="StrongPass123!",
            first_name="Agnes",
            last_name="Njeri",
        )
        Profile.objects.create(
            user=vet_user,
            role=vet_role,
            phone_number="+254700123456",
            professional_id="VET-200",
        )

        response = self.client.get(reverse("farmers_dashboard:service_finder"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Agnes Njeri")
        self.assertContains(response, "Active account")
        content = response.content.decode()
        self.assertLess(content.index("Agnes Njeri"), content.index("Dr. James Mwangi"))

    def test_service_finder_saves_message_and_shows_feedback(self):
        self._login_farmer()

        response = self.client.post(
            reverse("farmers_dashboard:service_finder"),
            data={
                "send_message": "1",
                "provider_key": "artificial_insemination-mary-chebet",
                "county": "nakuru",
                "service_type": "artificial_insemination",
                "message": "My cow showed heat signs this morning and I need service help.",
                "image": SimpleUploadedFile(
                    "heat-sign.png",
                    b"fake-image-content",
                    content_type="image/png",
                ),
            },
            follow=True,
        )

        self.assertEqual(ServiceProviderMessage.objects.count(), 1)
        self.assertEqual(ConversationThread.objects.count(), 1)
        message = ServiceProviderMessage.objects.get()
        thread = ConversationThread.objects.get()
        self.assertEqual(message.farmer, self.user)
        self.assertEqual(message.provider_name, "Mary Chebet")
        self.assertEqual(
            message.provider_service_type,
            ServiceProviderMessage.SERVICE_TYPE_ARTIFICIAL_INSEMINATION,
        )
        self.assertEqual(thread.farmer, self.user)
        self.assertEqual(thread.provider_name_snapshot, "Mary Chebet")
        self.assertEqual(thread.messages.count(), 1)
        self.assertEqual(thread.messages.first().attachments.count(), 1)
        self.assertContains(response, "Message sent to Mary Chebet")
        self.assertContains(response, "Mary Chebet")
        self.assertContains(response, "My cow showed heat signs this morning")

    def test_messages_page_can_start_conversation_with_selected_provider(self):
        self._login_farmer()

        response = self.client.post(
            reverse("farmers_dashboard:messages"),
            data={
                "start_conversation": "1",
                "provider_key": "veterinary-dr-james-mwangi",
                "county": "",
                "service_type": "",
                "message": "My cow has shown labour signs and I need urgent help.",
            },
            follow=True,
        )

        self.assertEqual(ServiceProviderMessage.objects.count(), 1)
        self.assertEqual(ConversationThread.objects.count(), 1)
        thread = ConversationThread.objects.get()
        self.assertEqual(thread.provider_name_snapshot, "Dr. James Mwangi")
        self.assertEqual(thread.messages.count(), 1)
        self.assertContains(response, "Message sent to Dr. James Mwangi.")
        self.assertContains(response, "My cow has shown labour signs and I need urgent help.")

    def test_service_finder_assigns_registered_vet_threads_to_live_account(self):
        self._login_farmer()
        vet_role, _ = Role.objects.get_or_create(
            slug="veterinary",
            defaults={
                "name": "Veterinary",
                "dashboard_namespace": "veterinary_dashboard",
                "default_path": "/veterinary/",
            },
        )
        vet_user = User.objects.create_user(
            username="assigned-vet",
            email="assigned-vet@example.com",
            password="StrongPass123!",
            first_name="Grace",
            last_name="Wairimu",
        )
        Profile.objects.create(
            user=vet_user,
            role=vet_role,
            phone_number="+254711000111",
            professional_id="VET-310",
        )

        response = self.client.post(
            reverse("farmers_dashboard:service_finder"),
            data={
                "send_message": "1",
                "provider_key": f"registered-veterinary-{vet_user.pk}",
                "county": "",
                "service_type": "veterinary",
                "message": "I need help reviewing a calving case today.",
            },
            follow=True,
        )

        thread = ConversationThread.objects.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(thread.assigned_veterinary_user, vet_user)
        self.assertEqual(thread.provider_name_snapshot, "Grace Wairimu")
        self.assertContains(response, "I need help reviewing a calving case today.")
        vet_notification = Notification.objects.get(
            recipient=vet_user,
            notification_type=Notification.TYPE_NEW_FARMER_MESSAGE,
            thread=thread,
        )
        self.assertIsNone(vet_notification.read_at)

        self.client.force_login(vet_user)
        vet_response = self.client.get(
            reverse("veterinary_dashboard:messages_thread", args=[thread.pk])
        )

        self.assertEqual(vet_response.status_code, 200)
        self.assertContains(vet_response, "Grace Wairimu")
        self.assertContains(vet_response, "I need help reviewing a calving case today.")
        vet_notification.refresh_from_db()
        self.assertIsNotNone(vet_notification.read_at)

        reply_response = self.client.post(
            reverse("veterinary_dashboard:messages_thread", args=[thread.pk]),
            data={"body": "Please keep her comfortable and send another update soon."},
            follow=True,
        )
        self.assertEqual(thread.messages.count(), 2)
        self.assertContains(reply_response, "Reply sent to the farmer.")
        farmer_notification = Notification.objects.get(
            recipient=self.user,
            notification_type=Notification.TYPE_PROVIDER_REPLIED,
            thread=thread,
        )
        self.assertIsNone(farmer_notification.read_at)

        self.client.force_login(self.user)
        farmer_response = self.client.get(
            reverse("farmers_dashboard:messages_thread", args=[thread.pk])
        )
        self.assertEqual(farmer_response.status_code, 200)
        self.assertContains(farmer_response, "Please keep her comfortable and send another update soon.")
        farmer_notification.refresh_from_db()
        self.assertIsNotNone(farmer_notification.read_at)

    def test_farmer_message_thread_marks_vet_reply_notification_read_on_open(self):
        self._login_farmer()
        thread = ConversationThread.objects.create(
            farmer=self.user,
            provider_key="veterinary-dr-james-mwangi",
            provider_name_snapshot="Dr. James Mwangi",
            provider_title_snapshot="Large animal veterinarian",
            provider_service_type="veterinary",
            subject="Daisy support request",
        )
        thread.messages.create(
            sender=self.user,
            sender_role_snapshot="farmer",
            body="I need help with Daisy.",
        )
        vet_role, _ = Role.objects.get_or_create(
            slug="veterinary",
            defaults={
                "name": "Veterinary",
                "dashboard_namespace": "veterinary_dashboard",
                "default_path": "/veterinary/",
            },
        )
        vet_user = User.objects.create_user(
            username="vet-helper",
            email="vet-helper@example.com",
            password="StrongPass123!",
        )
        Profile.objects.create(user=vet_user, role=vet_role)
        reply = thread.messages.create(
            sender=vet_user,
            sender_role_snapshot="veterinary",
            body="Please keep the cow isolated and send one photo.",
        )
        notification = Notification.objects.create(
            recipient=self.user,
            actor=vet_user,
            notification_type=Notification.TYPE_PROVIDER_REPLIED,
            title="New reply from the veterinary team",
            body="Please keep the cow isolated and send one photo.",
            action_url=reverse("farmers_dashboard:messages_thread", args=[thread.pk]),
            thread=thread,
        )

        response = self.client.get(
            reverse("farmers_dashboard:messages_thread", args=[thread.pk])
        )

        notification.refresh_from_db()
        reply.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please keep the cow isolated and send one photo.")
        self.assertIsNotNone(notification.read_at)
        self.assertIsNotNone(reply.read_at)

    def test_farmer_can_save_farm_location(self):
        self._login_farmer()

        response = self.client.post(
            reverse("farmers_dashboard:location"),
            data={
                "latitude": "-0.303100",
                "longitude": "36.080000",
                "source": "manual_pin",
            },
            follow=True,
        )

        profile = self.user.profile
        profile.refresh_from_db()
        self.assertEqual(f"{profile.farm_latitude:.6f}", "-0.303100")
        self.assertEqual(f"{profile.farm_longitude:.6f}", "36.080000")
        self.assertEqual(profile.farm_location_source, "manual_pin")
        self.assertIsNotNone(profile.farm_location_updated_at)
        self.assertContains(response, "Farm location saved")

    def test_tracking_page_shows_guided_reproductive_dates(self):
        self._login_farmer()
        cow = self._create_cow(
            reproductive_status=Cow.REPRODUCTIVE_STATUS_INSEMINATED,
            tracking_stage=Cow.STAGE_INSEMINATED,
            is_pregnant=False,
            insemination_type=Cow.INSEMINATION_TYPE_ARTIFICIAL,
            last_heat_date=timezone.localdate() - timedelta(days=25),
            insemination_date=timezone.localdate() - timedelta(days=4),
            expected_calving_date=None,
        )

        response = self.client.get(reverse("farmers_dashboard:cow_tracking", args=[cow.pk]))

        self.assertContains(response, "Already inseminated")
        self.assertContains(response, "Artificial insemination")
        self.assertContains(response, "Next important dates")
        self.assertContains(response, "Past reproductive events")
        self.assertContains(response, "Return-to-heat watch")
        self.assertContains(response, "Pregnancy check window")
        self.assertContains(response, "Cow registered")
        self.assertNotContains(response, "Tracking calendar")

    def test_tracking_page_shows_active_insemination_request_panel(self):
        self._login_farmer()
        cow = self._create_cow(
            reproductive_status=Cow.REPRODUCTIVE_STATUS_NOT_INSEMINATED,
            tracking_stage=Cow.STAGE_REGISTERED,
            is_pregnant=False,
            last_heat_date=timezone.localdate() - timedelta(days=2),
            insemination_type=Cow.INSEMINATION_TYPE_ARTIFICIAL,
            expected_calving_date=None,
        )
        InseminationRequest.objects.create(
            cow=cow,
            farmer=self.user,
            service_type=Cow.INSEMINATION_TYPE_ARTIFICIAL,
            status=InseminationRequest.STATUS_PENDING,
        )

        response = self.client.get(reverse("farmers_dashboard:cow_tracking", args=[cow.pk]))

        self.assertContains(response, "Insemination support")
        self.assertContains(response, "Pending")
        self.assertContains(response, "Open service finder")

    def test_tracking_page_can_create_insemination_request_when_missing(self):
        self._login_farmer()
        cow = self._create_cow(
            reproductive_status=Cow.REPRODUCTIVE_STATUS_NOT_INSEMINATED,
            tracking_stage=Cow.STAGE_REGISTERED,
            is_pregnant=False,
            last_heat_date=timezone.localdate() - timedelta(days=1),
            insemination_type=Cow.INSEMINATION_TYPE_NATURAL,
            expected_calving_date=None,
        )

        response = self.client.post(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            {"request_insemination": "1"},
            follow=True,
        )

        self.assertEqual(InseminationRequest.objects.filter(cow=cow).count(), 1)
        request_record = InseminationRequest.objects.get(cow=cow)
        self.assertEqual(
            request_record.service_type,
            Cow.INSEMINATION_TYPE_NATURAL,
        )
        self.assertContains(response, "Insemination support has been requested")

    def test_tracking_page_records_insemination_event_and_updates_upcoming_dates(self):
        self._login_farmer()
        cow = self._create_cow(
            reproductive_status=Cow.REPRODUCTIVE_STATUS_NOT_INSEMINATED,
            tracking_stage=Cow.STAGE_REGISTERED,
            is_pregnant=False,
            last_heat_date=timezone.localdate() - timedelta(days=1),
            insemination_type=Cow.INSEMINATION_TYPE_ARTIFICIAL,
            expected_calving_date=None,
        )
        request_record = InseminationRequest.objects.create(
            cow=cow,
            farmer=self.user,
            service_type=Cow.INSEMINATION_TYPE_ARTIFICIAL,
            status=InseminationRequest.STATUS_PENDING,
        )

        response = self.client.post(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            {
                "record_event": "1",
                "event_type": ReproductiveEvent.EVENT_INSEMINATION_RECORDED,
                "event_date": timezone.localdate().isoformat(),
                "notes": "Service completed today.",
            },
            follow=True,
        )

        cow.refresh_from_db()
        request_record.refresh_from_db()
        self.assertEqual(cow.tracking_stage, Cow.STAGE_INSEMINATED)
        self.assertEqual(cow.reproductive_status, Cow.REPRODUCTIVE_STATUS_INSEMINATED)
        self.assertIsNotNone(cow.expected_calving_date)
        self.assertEqual(request_record.status, InseminationRequest.STATUS_COMPLETED)
        self.assertTrue(
            ReproductiveEvent.objects.filter(
                cow=cow,
                event_type=ReproductiveEvent.EVENT_INSEMINATION_RECORDED,
            ).exists()
        )
        self.assertContains(response, "Pregnancy check window")
        self.assertContains(response, "Next important dates")
        self.assertContains(response, "Service completed today.")

    def test_tracking_page_records_pregnancy_loss_and_keeps_history(self):
        self._login_farmer()
        insemination_date = timezone.localdate() - timedelta(days=40)
        cow = self._create_cow(
            reproductive_status=Cow.REPRODUCTIVE_STATUS_PREGNANCY_CONFIRMED,
            tracking_stage=Cow.STAGE_PREGNANT,
            is_pregnant=True,
            last_heat_date=insemination_date - timedelta(days=1),
            insemination_date=insemination_date,
            pregnancy_confirmation_date=timezone.localdate() - timedelta(days=8),
            expected_calving_date=timezone.localdate() + timedelta(days=240),
        )
        ReproductiveEvent.objects.create(
            cow=cow,
            recorded_by=self.user,
            event_type=ReproductiveEvent.EVENT_INSEMINATION_RECORDED,
            event_date=insemination_date,
        )
        ReproductiveEvent.objects.create(
            cow=cow,
            recorded_by=self.user,
            event_type=ReproductiveEvent.EVENT_PREGNANCY_CONFIRMED,
            event_date=timezone.localdate() - timedelta(days=8),
        )

        response = self.client.post(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            {
                "record_event": "1",
                "event_type": ReproductiveEvent.EVENT_PREGNANCY_NOT_KEPT,
                "event_date": timezone.localdate().isoformat(),
                "notes": "Pregnancy did not continue.",
            },
            follow=True,
        )

        cow.refresh_from_db()
        self.assertFalse(cow.is_pregnant)
        self.assertIsNone(cow.insemination_date)
        self.assertIsNone(cow.expected_calving_date)
        self.assertEqual(cow.tracking_stage, Cow.STAGE_REGISTERED)
        self.assertTrue(cow.needs_attention)
        self.assertEqual(cow.attention_reason, "Pregnancy did not continue.")
        self.assertContains(response, "Pregnancy not kept")
        self.assertContains(response, "Insemination recorded")
        self.assertContains(response, "Pregnancy did not continue.")

    def test_tracking_page_updates_stage_and_attention(self):
        self._login_farmer()
        cow = self._create_cow(
            needs_attention=False,
            reproductive_status=Cow.REPRODUCTIVE_STATUS_PREGNANCY_CONFIRMED,
            tracking_stage=Cow.STAGE_PREGNANT,
        )

        stage_response = self.client.post(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            {"tracking_stage": Cow.STAGE_ACTIVE_LABOR},
            follow=True,
        )
        cow.refresh_from_db()
        self.assertEqual(cow.tracking_stage, Cow.STAGE_ACTIVE_LABOR)
        self.assertContains(stage_response, "tracking stage updated")

        attention_response = self.client.post(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            {
                "toggle_attention": "1",
                "attention_reason": "Eating less than usual.",
            },
            follow=True,
        )
        cow.refresh_from_db()
        self.assertTrue(cow.needs_attention)
        self.assertEqual(cow.attention_reason, "Eating less than usual.")
        self.assertContains(attention_response, "marked for a check")

        stable_response = self.client.post(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk]),
            {"toggle_attention": "1"},
            follow=True,
        )
        cow.refresh_from_db()
        self.assertFalse(cow.needs_attention)
        self.assertEqual(cow.attention_reason, "")
        self.assertContains(stable_response, "marked as stable")

    def test_farmer_can_create_morning_and_evening_milk_record(self):
        self._login_farmer()
        cow = self._create_cow()

        response = self.client.post(
            reverse("farmers_dashboard:milk_records"),
            {
                "cow": cow.pk,
                "record_date": timezone.localdate().isoformat(),
                "morning_yield_liters": "5.25",
                "evening_yield_liters": "7.25",
            },
            follow=True,
        )

        record = MilkRecord.objects.get()
        self.assertEqual(record.cow, cow)
        self.assertEqual(str(record.morning_yield_liters), "5.25")
        self.assertEqual(str(record.evening_yield_liters), "7.25")
        self.assertEqual(str(record.daily_yield_liters), "12.50")
        self.assertContains(response, "Milk record for Daisy")
        self.assertContains(response, "12.50 L")
        self.assertContains(response, "5.25 L")
        self.assertContains(response, "7.25 L")

    def test_cow_page_shows_recent_milk_records_for_that_cow(self):
        self._login_farmer()
        cow = self._create_cow()
        other_cow = self._create_cow(name="Bella", cow_number="COW-002")
        MilkRecord.objects.create(
            cow=cow,
            record_date=timezone.localdate(),
            daily_yield_liters="12.50",
            morning_yield_liters="5.25",
            evening_yield_liters="7.25",
        )
        MilkRecord.objects.create(
            cow=other_cow,
            record_date=timezone.localdate(),
            daily_yield_liters="8.00",
            morning_yield_liters="4.00",
            evening_yield_liters="4.00",
        )

        response = self.client.get(
            reverse("farmers_dashboard:cow_tracking", args=[cow.pk])
        )

        self.assertContains(response, "Session details")
        self.assertContains(response, "12.50 L")
        self.assertNotContains(response, "8.00 L")
        self.assertContains(response, "Cow information")
        self.assertContains(response, "Farmer notes")
        self.assertContains(response, f"?cow={cow.pk}")

    def test_milk_page_can_start_from_one_cows_record(self):
        self._login_farmer()
        cow = self._create_cow()
        other_cow = self._create_cow(name="Bella", cow_number="COW-002")
        for target_cow, total in ((cow, "12.00"), (other_cow, "8.00")):
            MilkRecord.objects.create(
                cow=target_cow,
                record_date=timezone.localdate(),
                daily_yield_liters=total,
                morning_yield_liters=str(float(total) / 2),
                evening_yield_liters=str(float(total) / 2),
            )

        response = self.client.get(
            reverse("farmers_dashboard:milk_records"),
            {"cow": cow.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_cow"], cow)
        self.assertEqual(str(response.context["milk_form"]["cow"].value()), str(cow.pk))
        self.assertEqual(response.context["milk_records_page"].paginator.count, 1)
        self.assertContains(response, "Milk records for Daisy")

    def test_database_rejects_a_daily_total_that_does_not_match_sessions(self):
        self._login_farmer()
        cow = self._create_cow()
        record = MilkRecord.objects.create(
            cow=cow,
            record_date=timezone.localdate(),
            daily_yield_liters="12.50",
            morning_yield_liters="5.25",
            evening_yield_liters="7.25",
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                MilkRecord.objects.filter(pk=record.pk).update(
                    daily_yield_liters="99.00"
                )

        record.refresh_from_db()
        self.assertEqual(str(record.daily_yield_liters), "12.50")

    def test_explicit_zero_yield_is_saved_as_a_measurement(self):
        self._login_farmer()
        cow = self._create_cow()

        response = self.client.post(
            reverse("farmers_dashboard:milk_records"),
            {
                "cow": cow.pk,
                "record_date": timezone.localdate().isoformat(),
                "morning_yield_liters": "0.00",
                "evening_yield_liters": "0.00",
            },
            follow=True,
        )

        record = MilkRecord.objects.get()
        self.assertEqual(str(record.daily_yield_liters), "0.00")
        self.assertContains(response, "0.00 L")

    def test_both_milking_sessions_are_required(self):
        self._login_farmer()
        cow = self._create_cow()

        response = self.client.post(
            reverse("farmers_dashboard:milk_records"),
            {
                "cow": cow.pk,
                "record_date": timezone.localdate().isoformat(),
                "morning_yield_liters": "5.00",
                "evening_yield_liters": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required")
        self.assertEqual(MilkRecord.objects.count(), 0)

    def test_combined_session_total_must_fit_the_daily_total_field(self):
        self._login_farmer()
        cow = self._create_cow()

        response = self.client.post(
            reverse("farmers_dashboard:milk_records"),
            {
                "cow": cow.pk,
                "record_date": timezone.localdate().isoformat(),
                "morning_yield_liters": "700000.00",
                "evening_yield_liters": "400000.00",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "combined daily total exceeds")
        self.assertEqual(MilkRecord.objects.count(), 0)

    def test_farmer_can_correct_daily_milk_record(self):
        self._login_farmer()
        cow = self._create_cow()
        record = MilkRecord.objects.create(
            cow=cow,
            record_date=timezone.localdate() - timedelta(days=1),
            daily_yield_liters="10.00",
        )

        response = self.client.post(
            reverse("farmers_dashboard:milk_record_edit", args=[record.pk]),
            {
                "cow": cow.pk,
                "record_date": record.record_date.isoformat(),
                "morning_yield_liters": "5.00",
                "evening_yield_liters": "6.25",
            },
            follow=True,
        )

        record.refresh_from_db()
        self.assertEqual(str(record.morning_yield_liters), "5.00")
        self.assertEqual(str(record.evening_yield_liters), "6.25")
        self.assertEqual(str(record.daily_yield_liters), "11.25")
        self.assertContains(response, "Milk record for Daisy")

    def test_legacy_daily_record_is_preserved_and_labeled_when_editing(self):
        self._login_farmer()
        cow = self._create_cow()
        record = MilkRecord.objects.create(
            cow=cow,
            record_date=timezone.localdate() - timedelta(days=1),
            daily_yield_liters="10.00",
        )

        response = self.client.get(
            reverse("farmers_dashboard:milk_record_edit", args=[record.pk])
        )

        self.assertContains(response, "older record has only a daily total")
        self.assertContains(response, "10.00 L")

    def test_milk_record_rejects_negative_future_and_duplicate_values(self):
        self._login_farmer()
        cow = self._create_cow()
        url = reverse("farmers_dashboard:milk_records")
        today = timezone.localdate()

        negative_response = self.client.post(
            url,
            {
                "cow": cow.pk,
                "record_date": today.isoformat(),
                "morning_yield_liters": "-1.00",
                "evening_yield_liters": "2.00",
            },
        )
        self.assertEqual(negative_response.status_code, 200)
        self.assertEqual(MilkRecord.objects.count(), 0)

        future_response = self.client.post(
            url,
            {
                "cow": cow.pk,
                "record_date": (today + timedelta(days=1)).isoformat(),
                "morning_yield_liters": "1.00",
                "evening_yield_liters": "1.00",
            },
        )
        self.assertEqual(future_response.status_code, 200)
        self.assertContains(future_response, "cannot be dated in the future")
        self.assertEqual(MilkRecord.objects.count(), 0)

        MilkRecord.objects.create(
            cow=cow,
            record_date=today,
            daily_yield_liters="4.00",
        )
        duplicate_response = self.client.post(
            url,
            {
                "cow": cow.pk,
                "record_date": today.isoformat(),
                "morning_yield_liters": "2.00",
                "evening_yield_liters": "3.00",
            },
        )
        self.assertEqual(duplicate_response.status_code, 200)
        self.assertEqual(MilkRecord.objects.count(), 1)

    def test_farmer_cannot_view_or_assign_another_farmers_milk_record(self):
        self._login_farmer()
        own_cow = self._create_cow()
        other_user = User.objects.create_user(
            username="other-farmer",
            email="other@example.com",
            password="StrongPass123!",
        )
        other_cow = Cow.objects.create(
            owner=other_user,
            cow_number="COW-OTHER",
            name="Other cow",
            breed=Cow.BREED_FRIESIAN,
        )
        other_record = MilkRecord.objects.create(
            cow=other_cow,
            record_date=timezone.localdate(),
            daily_yield_liters="8.00",
        )

        list_response = self.client.get(reverse("farmers_dashboard:milk_records"))
        edit_response = self.client.get(
            reverse("farmers_dashboard:milk_record_edit", args=[other_record.pk])
        )
        tampered_post = self.client.post(
            reverse("farmers_dashboard:milk_records"),
            {
                "cow": other_cow.pk,
                "record_date": timezone.localdate().isoformat(),
                "morning_yield_liters": "4.00",
                "evening_yield_liters": "5.00",
            },
        )

        self.assertEqual(edit_response.status_code, 404)
        self.assertContains(list_response, own_cow.name)
        self.assertNotContains(list_response, other_cow.name)
        self.assertEqual(MilkRecord.objects.count(), 1)
        self.assertEqual(tampered_post.status_code, 200)

    def test_milk_records_page_requires_farmer_role(self):
        veterinary_role, _ = Role.objects.get_or_create(
            slug="veterinary",
            defaults={
                "name": "Veterinary",
                "dashboard_namespace": "veterinary_dashboard",
                "default_path": "/veterinary/",
            },
        )
        Profile.objects.create(user=self.user, role=veterinary_role)
        self.client.force_login(self.user)

        response = self.client.get(reverse("farmers_dashboard:milk_records"))

        self.assertRedirects(response, "/veterinary/", fetch_redirect_response=False)

    def test_farmer_dashboard_redirects_other_roles(self):
        other_role, _ = Role.objects.get_or_create(
            slug="veterinary",
            defaults={
                "name": "Veterinary",
                "dashboard_namespace": "veterinary_dashboard",
                "default_path": "/veterinary/",
            },
        )
        Profile.objects.create(user=self.user, role=other_role)
        self.client.force_login(self.user)

        response = self.client.get(reverse("farmers_dashboard:dashboard"))

        self.assertRedirects(response, "/veterinary/", fetch_redirect_response=False)

    def test_superuser_can_access_farmer_dashboard(self):
        admin_user = User.objects.create_superuser(
            username="admin-farmer-dash",
            email="admin-farmer-dash@example.com",
            password="StrongPass123!",
        )
        Profile.objects.create(user=admin_user, role=self.role)
        self.client.force_login(admin_user)

        response = self.client.get(reverse("farmers_dashboard:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Farmer Dashboard")
