# Pack publication Medium — Virtual Threads

## Contenu

- **`virtual-threads-medium-FINAL.md`** : l'article complet (markdown)
- **`schemas/`** : 10 images PNG correspondant aux schémas de l'article

## Workflow de publication Medium

### Étape 1 — Importer le texte de l'article

1. Mets à jour ton Gist [tourem/d8e5a68322ce0961fc03df0ff26b4a22](https://gist.github.com/tourem/d8e5a68322ce0961fc03df0ff26b4a22) avec le contenu de `virtual-threads-medium-FINAL.md`
2. Va sur [medium.com/p/import](https://medium.com/p/import)
3. Colle l'URL Raw du Gist, clique **Import**
4. Medium crée un brouillon avec **tout le texte, le code Java, les listes, les blockquotes**
5. Les images ne s'afficheront pas (URLs externes bloquées) — c'est normal, c'est l'étape 2

### Étape 2 — Remplacer les liens images par les vraies images

Dans le brouillon Medium, tu verras des **lignes de texte cassées** à 10 endroits (ce sont les `![alt](url)` que Medium n'a pas pu télécharger). Pour chacune :

1. **Supprime la ligne cassée**
2. Clique sur le **+** qui apparaît dans la marge gauche
3. Choisis l'icône **image**
4. Sélectionne le PNG correspondant depuis `schemas/`
5. Passe au suivant

### Ordre d'insertion des images

Voici l'ordre exact où apparaissent les images dans l'article :

| Position | Fichier PNG | Contexte (dernière phrase avant l'image) |
|---|---|---|
| 1 | `01-cpu-thread-os.png` | "...Le modèle a trois acteurs distincts :" |
| 2 | `06-thread-frozen-callstack.png` | "...il est gelé en pleine descente dans la pile d'appels :" |
| 3 | `02-mono-thread-timeline.png` | "...Voilà ce qui se passe avec 3 requêtes simultanées :" |
| 4 | `03-parallel-threads-timeline.png` | "...tous les threads peuvent travailler en parallèle." |
| 5 | `04-thread-cpu-vs-wait.png` | "...regardons de près ce que fait un thread pendant qu'il traite une requête." |
| 6 | `05-pool-200-threads-state.png` | "...voici l'état des 200 threads du pool :" |
| 7 | `07-virtual-threads-architecture.png` | "### L'architecture en trois niveaux" |
| 8 | `08-vt-mount-unmount-sequence.png` | "...la JVM démonte le VT..." (section "Le mécanisme de démontage / remontage") |
| 9 | `09-classic-vs-virtual-occupation.png` | "### Comparaison sur 330 ms" |
| 10 | `10-cpu-bound-no-gain.png` | "...il utilise le CPU à fond, en continu." (section Limite 1) |

### Étape 3 — Vérifier et publier

- Relis l'article dans le brouillon Medium
- Ajoute une **image de couverture** (optionnel) et des **tags** (`Java`, `Spring Boot`, `Virtual Threads`, `Concurrency`, `Backend`)
- Clique sur **Publish** !

## Astuces Medium

- **Image de couverture** : tu peux réutiliser le schéma 07 (architecture VTs) en grand
- **Légende sous image** : Medium ajoute automatiquement un champ "Type caption" — utile pour expliquer chaque schéma
- **Sous-titre** : Medium proposera "Java vient enfin de rattraper Erlang, Go et les autres..." comme sous-titre — accepte
- **Temps de lecture estimé** : ~25 minutes (article technique long mais structuré)
