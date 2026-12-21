# SqlDesigner
Application web de conception de schémas SQL (FastAPI + React).
Je suis en apprentissage : explique chaque nouvelle notion.

## Fonctionnalité en cours : génération de schéma par IA
L'utilisateur décrit sa base ; l'IA propose un brouillon ; le code le valide
et l'exécute sur SQLite en mémoire ; l'utilisateur confirme avant écriture.

## Règles absolues
1. Rien n'est écrit dans la base avant la confirmation explicite de l'utilisateur.
2. Toute sortie du modèle est validée (Pydantic) puis vérifiée (SQL exécuté). Jamais de confiance directe.
3. La clé API vient de ANTHROPIC_API_KEY, côté serveur. Jamais dans le code, jamais dans Git, jamais côté frontend.
4. Le code IA vit dans backend/ai/. Réutiliser sql_export.py et schemas.py plutôt que de les dupliquer.
5. Les tests ne font JAMAIS d'appel réseau réel : utiliser un faux client.

## Méthode
- Proposer un plan et attendre ma validation avant d'écrire du code.
- Petites étapes, lancer `pytest` après chacune.
- Commits en anglais, un par étape. Ne jamais supprimer de fichier sans demander.