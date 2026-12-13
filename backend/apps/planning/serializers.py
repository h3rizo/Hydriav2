from rest_framework import serializers
from .models import PlanningDetail, TypeActivite, ActivitePoste
from apps.employees.models import Employe
from apps.organization.models import Ouvrage


class TypeActiviteSerializer(serializers.ModelSerializer):
    class Meta:
        model = TypeActivite
        fields = ['id', 'nomtype', 'description', 'is_active']


class ActivitePosteSerializer(serializers.ModelSerializer):
    type_activite_nom = serializers.CharField(source='type_activite.nomtype', read_only=True)
    
    class Meta:
        model = ActivitePoste
        fields = [
            'id', 'nom', 'description', 'type_activite', 'type_activite_nom',
            'is_active', 'frequence_mois', 'mode_frequence'
        ]


class EmployeSimpleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Employe
        fields = ['id', 'emp_id', 'emp_firstname', 'emp_lastname', 'full_name']


class OuvrageSimpleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ouvrage
        fields = ['id', 'nom_ouvrage', 'observation']


class PlanningDetailSerializer(serializers.ModelSerializer):
    designation = serializers.CharField(source='designation.nom', read_only=True)
    equipement_nom = serializers.CharField(source='equipement_constitutif.nom', read_only=True)
    point_eau_code = serializers.CharField(source='point_eau.code_point_eau', read_only=True)
    point_a_nom = serializers.CharField(source='point_a.nom_village', read_only=True)
    point_b_nom = serializers.CharField(source='point_b.nom_village', read_only=True)

    class Meta:
        model = PlanningDetail
        fields = [
            'id', 'designation', 'quantity', 'pu', 'montant', 'acheteur',
            'equipement_nom', 'point_eau_code', 'trajet', 'point_a_nom', 'point_b_nom', 'moyen_transport'
        ]


class PlanningFilterSerializer(serializers.Serializer):
    employe = serializers.UUIDField(required=False)
    mois = serializers.CharField(max_length=7, required=False)  # Format: YYYY-MM
    ouvrage = serializers.UUIDField(required=False)
    type_activite = serializers.IntegerField(required=False)
    activite = serializers.UUIDField(required=False)
    validation = serializers.BooleanField(required=False)
