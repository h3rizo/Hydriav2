from django.db import migrations

SQL = r"""
-- Les pages écrivent encore le repère texte « BonLivraison ID: <uuid> » dans fiches_stock.notes.
-- Le lien bon_livraison_id (inventory/1020) est rempli par la base quand le bon existe.
CREATE OR REPLACE FUNCTION fiche_stock_bon_livraison_depuis_notes() RETURNS trigger AS $$
DECLARE
    v text;
BEGIN
    IF NEW.bon_livraison_id IS NULL AND NEW.notes IS NOT NULL THEN
        v := substring(NEW.notes from 'BonLivraison ID: ?([0-9a-fA-F-]{36})');
        IF v IS NOT NULL AND EXISTS (SELECT 1 FROM bons_livraison WHERE id = v::uuid) THEN
            NEW.bon_livraison_id := v::uuid;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER fiches_stock_bon_livraison_auto BEFORE INSERT OR UPDATE OF notes, bon_livraison_id ON fiches_stock
    FOR EACH ROW EXECUTE FUNCTION fiche_stock_bon_livraison_depuis_notes();
"""

REVERSE = """
DROP TRIGGER IF EXISTS fiches_stock_bon_livraison_auto ON fiches_stock;
DROP FUNCTION IF EXISTS fiche_stock_bon_livraison_depuis_notes();
"""


class Migration(migrations.Migration):
    """Refonte du planning, phase 7a : fiche de stock reliée à son bon de livraison par la base (additive)."""

    dependencies = [
        ('planning', '0080_miroir_reparations'),
        ('inventory', '1020_fichestock_bon_livraison'),
    ]

    operations = [migrations.RunSQL(SQL, REVERSE)]
