"""Cloisonnement par utilisateur : recherche globale, fiches de detail, tableaux de bord."""
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.organization.models import Ouvrage, TypeOuvrage

from .views import _acces_ouvrage_fiche_autorise, _perimetre_ouvrages_dashboard


def _employe_user(employe_id=1):
    return SimpleNamespace(
        is_superuser=False, client=None, employe=SimpleNamespace(id=employe_id),
    )


class FicheDetailGardeTests(TestCase):
    """Garde des fiches planning / equipement / modalite / carte sociale."""

    def test_superuser_autorise(self):
        user = SimpleNamespace(is_superuser=True)
        self.assertTrue(_acces_ouvrage_fiche_autorise(user, "x"))

    def test_employe_hors_perimetre_refuse(self):
        with patch("apps.employees.permissions.has_admin_access", return_value=False), \
             patch("apps.core.views.get_user_responsable_ouvrage_ids", return_value={"mien"}):
            self.assertTrue(_acces_ouvrage_fiche_autorise(_employe_user(), "mien"))
            self.assertFalse(_acces_ouvrage_fiche_autorise(_employe_user(), "autre"))

    def test_employe_perimetre_non_restreint_autorise(self):
        with patch("apps.employees.permissions.has_admin_access", return_value=False), \
             patch("apps.core.views.get_user_responsable_ouvrage_ids", return_value=None):
            self.assertTrue(_acces_ouvrage_fiche_autorise(_employe_user(), "autre"))

    def test_planning_sans_ouvrage_reserve_a_son_proprietaire(self):
        with patch("apps.employees.permissions.has_admin_access", return_value=False):
            self.assertTrue(_acces_ouvrage_fiche_autorise(_employe_user(7), None, 7))
            self.assertFalse(_acces_ouvrage_fiche_autorise(_employe_user(7), None, 8))
            self.assertFalse(_acces_ouvrage_fiche_autorise(_employe_user(7), None, None))

    def test_client_limite_a_son_ouvrage(self):
        user = SimpleNamespace(is_superuser=False, client=SimpleNamespace(ouvrage_id="le-sien"))
        self.assertTrue(_acces_ouvrage_fiche_autorise(user, "le-sien"))
        self.assertFalse(_acces_ouvrage_fiche_autorise(user, "autre"))

    def test_utilisateur_sans_employe_refuse(self):
        user = SimpleNamespace(is_superuser=False, client=None, employe=None)
        with patch("apps.employees.permissions.has_admin_access", return_value=False):
            self.assertFalse(_acces_ouvrage_fiche_autorise(user, "x"))


class PerimetreDashboardTests(TestCase):
    def test_superuser_sans_restriction(self):
        user = get_user_model().objects.create_superuser("cloison-admin", "a@example.com", "x")
        self.assertIsNone(_perimetre_ouvrages_dashboard(user))

    def test_utilisateur_sans_organisation_perimetre_vide_pas_tout(self):
        user = get_user_model().objects.create_user("cloison-sans-org", "b@example.com", "x")
        self.assertEqual(_perimetre_ouvrages_dashboard(user), set())


class EmployeSansBaseTests(TestCase):
    """filter_queryset_by_permissions ne retombe jamais sur « tout » sans base."""

    def _user(self):
        return SimpleNamespace(is_superuser=False, employe=SimpleNamespace(base=None))

    def test_employe_sans_base_ne_voit_rien(self):
        from apps.employees.permissions import filter_queryset_by_permissions
        with patch("apps.employees.permissions.is_visiteur", return_value=False), \
             patch("apps.employees.permissions.is_directeur_poste", return_value=False):
            result = filter_queryset_by_permissions(Ouvrage.objects.all(), self._user())
        self.assertFalse(result.exists())

    def test_directeur_sans_base_garde_la_vue_globale(self):
        from apps.employees.permissions import filter_queryset_by_permissions
        queryset = Ouvrage.objects.all()
        with patch("apps.employees.permissions.is_visiteur", return_value=False), \
             patch("apps.employees.permissions.is_directeur_poste", return_value=True):
            result = filter_queryset_by_permissions(queryset, self._user())
        self.assertIs(result, queryset)


class OuvragesVisiblesRechercheTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage="AEPG recherche perimetre")
        cls.mien = Ouvrage.objects.create(nom_ouvrage="Mon ouvrage", type_ouvrage=type_ouvrage)
        cls.autre = Ouvrage.objects.create(nom_ouvrage="Ouvrage voisin", type_ouvrage=type_ouvrage)

    def _visibles(self, *, responsable, visiteur=False):
        from .views_search_evolved import ouvrages_visibles_recherche
        base = "apps.core.views_search_evolved"
        with patch(f"{base}.filter_queryset_by_permissions", return_value=Ouvrage.objects.all()), \
             patch(f"{base}.is_visiteur", return_value=visiteur), \
             patch(f"{base}.get_user_responsable_ouvrage_ids", return_value=responsable):
            return set(ouvrages_visibles_recherche(object()).values_list("id", flat=True))

    def test_employe_limite_a_son_perimetre(self):
        self.assertEqual(self._visibles(responsable={self.mien.id}), {self.mien.id})

    def test_perimetre_vide_ne_montre_rien(self):
        self.assertEqual(self._visibles(responsable=set()), set())

    def test_directeur_ou_superuser_sans_restriction(self):
        self.assertEqual(self._visibles(responsable=None), {self.mien.id, self.autre.id})

    def test_visiteur_lecture_globale(self):
        self.assertEqual(
            self._visibles(responsable=set(), visiteur=True), {self.mien.id, self.autre.id},
        )


class RechercheGlobaleAncienneApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage="AEPG cloisonnement")
        Ouvrage.objects.create(nom_ouvrage="Ouvrage Cloison Secret", type_ouvrage=type_ouvrage)

    def test_connexion_obligatoire(self):
        response = self.client.get(reverse("core:api_search_global"), {"q": "Cloison"})
        self.assertEqual(response.status_code, 302)

    def test_utilisateur_sans_employe_ne_voit_aucun_ouvrage(self):
        user = get_user_model().objects.create_user("cloison-user", "c@example.com", "x")
        self.client.force_login(user)
        response = self.client.get(reverse("core:api_search_global"), {"q": "Cloison"})
        self.assertEqual(response.status_code, 200)
        types = {item["type"] for item in response.json().get("results", [])}
        self.assertNotIn("ouvrage", types)
