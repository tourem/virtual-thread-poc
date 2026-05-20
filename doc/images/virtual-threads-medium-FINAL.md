# Comprendre les Virtual Threads en partant de zéro

*Java vient enfin de rattraper Erlang, Go et les autres. Voici ce qui change, étape par étape, à partir d'un simple endpoint Spring Boot.*

---

## Java arrive (très) en retard à la fête

En septembre 2023, Java 21 sortait avec une fonctionnalité présentée comme révolutionnaire : les **virtual threads** (JEP 444). Le pitch ? Pouvoir traiter des dizaines de milliers de requêtes concurrentes avec du code séquentiel simple, là où il fallait avant choisir entre code lisible OU scalable.

Mais ce n'était pas vraiment nouveau. **D'autres langages le faisaient depuis longtemps** :

- **Erlang**, 1986 : les *processes* BEAM, conçus pour les centraux téléphoniques d'Ericsson. Quarante ans d'avance.
- **Go**, 2009 : les *goroutines* avec le mot-clé `go`. C'est Go qui a popularisé le concept auprès du grand public développeur.
- **Scala** : les *fibers* via Cats Effect (2017) et ZIO (2018).
- **Kotlin**, 2017 : les *coroutines* avec le mot-clé `suspend`.
- **JavaScript** a fait l'inverse : un seul thread + event loop. Différente philosophie, même objectif (scaler l'I/O).

Java arrive donc en dernier, avec 14 à 37 ans de retard. La bonne nouvelle : il l'a bien fait. La JVM permet désormais d'écrire du code bloquant ordinaire qui scale comme du réactif — et cet article explique exactement comment.

> On va prendre **un seul exemple** — un endpoint Spring Boot qui récupère les détails d'une commande — et le faire évoluer étape par étape. On part d'un serveur mono-thread (une requête à la fois), on passe par les threads classiques, et on arrive aux virtual threads. On finit par leurs limites.

---

## Le décor : notre endpoint Spring Boot

```java
@RestController
public class OrderController {

    @GetMapping("/orders/{id}")
    public OrderDetails getOrder(@PathVariable Long id) {
        Order order       = database.findOrder(id);        // ~100 ms
        Customer customer = database.findCustomer(order);  // ~80 ms
        Shipping shipping = shippingApi.track(id);         // ~150 ms
        return new OrderDetails(order, customer, shipping);
    }
}
```

Pour traiter **une** requête, le serveur doit :

1. Interroger la base pour la commande — **100 ms**
2. Interroger la base pour le client — **80 ms**
3. Appeler une API externe de livraison — **150 ms**

**Total : ~330 ms par requête.**

Mais voici le point crucial à garder en tête pendant tout l'article :

> Sur ces 330 ms, le serveur ne **calcule** presque rien. Il passe son temps à **attendre** : attendre que la base réponde, attendre que l'API réponde. Le travail CPU réel (assembler les objets, sérialiser le JSON) représente peut-être **5 ms**. Les **325 ms restants, c'est de l'attente pure**.

C'est cette asymétrie — beaucoup d'attente, peu de calcul — qui est au cœur de toute l'histoire des virtual threads.

**L'analogie du restaurant.** On va suivre tout l'article avec une image : un restaurant. Les **clients à table** sont les requêtes des utilisateurs. Les **serveurs** (le personnel) sont les threads. Quand un serveur prend une commande et l'apporte en cuisine, **la cuisine met du temps à préparer le plat** — c'est l'attente I/O. La question centrale sera : *que fait le serveur pendant que la cuisine prépare le plat ?*

---

## D'abord : qu'est-ce qu'un thread, vraiment ?

Avant de plonger dans la mécanique, posons un fait souvent passé sous silence : **un thread n'exécute pas de code de sa propre initiative**.

C'est le **processeur (CPU)** qui est l'unique **moteur actif** : il lit et exécute les instructions une par une depuis la mémoire. Le thread, lui, est une **structure de données passive** — un *contexte d'exécution* qui contient toutes les informations dont le CPU a besoin pour savoir **quoi faire et où on en est** :

- Un **Program Counter (PC)** : l'adresse de la prochaine instruction
- Un **Stack Pointer (SP)** : où est la pile en mémoire
- Les **valeurs des registres** sauvegardées
- Une **pile d'appels** (les frames des méthodes appelées, leurs variables locales)

Le modèle a trois acteurs distincts :

![Le modèle CPU / Thread / OS](https://mermaid.ink/img/pako:eNqNkt1q20AQhV9lWN8kIGPHbloqhECxZSpIbREpIaHuhbwaWUvWUrI_xMXOu3fkFYkvs-zFsGfmfDPDHhhvS2Q-q2T7xutCGchv1g3QWWV_1izYhNlTlse_Y4gf09tVkkd5slrCRcZrLK1EdRmMNmGwUaNwjlyUCK8WJZhaYVGenk1rVYOgrXLSLL1fs7-OkZ_SHCf_dRdHc7jQRllurEJIoyxLHuJPQjrzIEs9ULgVlIbagxch8aQFIlwiVIUwcJfESyCsAY1WBiMRfgAJ7mgUEIpkKLhB6i2a5cniE3VLPkh3j9waR5CoQTSuPdE2-sN0lcFwGB7XrNBabGlWif0CoLBu3mM_6vnYfVHV7YdoVMTbxuDeYJfflZ2StflHEjEqIaU_-Bb9HMcTj9pon9EfjMfjPh6-idLU_vRl7_FWtsofVFV1btFTnc3iOvo-mX7JhrRzm25zzuNHPJ9Orr7qwTy2Q7UrRMn8AzM17rp_V2JVWGnY-_t_9p7RsQ?type=png&bgColor=ffffff)

**Dans la suite**, par commodité, on écrira parfois « le thread exécute » ou « le thread attend » — c'est un raccourci, à comprendre comme *« le CPU exécute, en utilisant le contexte de ce thread »*. Cette nuance permet de comprendre **pourquoi** un thread peut être « bloqué sans rien faire » et **pourquoi** les virtual threads peuvent libérer la ressource coûteuse pendant l'attente.

---

## En bref : ce que permettent les virtual threads

Avant de dérouler l'histoire étape par étape, posons en deux minutes **l'idée centrale**.

### Ce qu'on voudrait faire

Le modèle idéal serait simple : **un thread par requête**, qui traite la requête de bout en bout, avec du code lisible et séquentiel. Et quand ce thread se met à attendre une I/O, on aimerait que **le thread système qui le faisait tourner** puisse aller **servir une autre requête** pendant ce temps — pour ne pas immobiliser cette ressource pendant l'attente.

C'est exactement ce que permettent les **virtual threads** : on écrit toujours « un thread par requête » avec du code bloquant simple, mais quand l'un d'eux attend, **le thread système qui le portait se détache** de cette tâche et part en porter d'autres. On peut avoir des centaines de milliers de tâches en cours — un virtual thread par requête — sur quelques threads système seulement.

### Pourquoi un thread classique ne peut PAS faire ça tout seul

La question naturelle : pourquoi un vrai thread système ne fait-il pas déjà ça ?

La réponse tient à **ce qu'est réellement un thread**. Quand un thread classique exécute votre code, il est « positionné » à un endroit très précis : il est *dans* la méthode `findOrder()`, elle-même appelée *depuis* `getOrder()`, elle-même appelée *depuis* le code de Tomcat. Toute cette position — la **pile d'appels**, les variables locales, l'endroit exact où on en est — **EST** le thread.

Quand ce thread appelle `socket.read()` et qu'aucune donnée n'est encore disponible, il est **gelé** en pleine descente dans la pile d'appels :

![Le thread gelé dans la pile d'appels](https://mermaid.ink/img/pako:eNqlkk9LwzAYh79KyC4KrS0KO5QSWP9sDAQvu1kPafPWhqXJSF6ZMvbdbZuKDuZpSQ55eX48_AI50cYIoAltlTk2HbdIdkWlybBWrxVNazZyMpyd6RuOaVSzir75ROYT74AvVoC9u7-guaet1OIaLjx2ptkDPljgwgfS2kZsUz6XZJtvpyGVjCOCFkSBI8JoDeAmMtRSnNTcQRrJX_WKhCEj2VxyGvK50zTMD3T4pWAIt1KpZFHG4w4cWrOHZBHHP_fwKAV2yePhM2iMMnZifw3ZzYb8ZkMxG9brZbbM_jc8XRhoQHuwPZeCJieKHfTjVxDQ8g-F9Hz-BtAdpYg?type=png&bgColor=ffffff)

Le système met le thread **en sommeil**. Pour traiter une autre requête, il devrait **quitter cette position** : sortir de `socket.read()`, puis de `findOrder()`, puis de `getOrder()`. Mais il **ne peut pas** sortir de `socket.read()` — la méthode n'a pas fini, elle attend justement les données.

Le thread est donc **coincé**. Pas par mauvaise conception, mais parce que **son état d'exécution est soudé au thread système lui-même** : c'est un **bloc indivisible géré par le noyau**.

**Au restaurant.** Imaginez un serveur qui n'a **pas le droit de poser sa commande en cours**. Une fois qu'il s'est occupé de la table 5, il doit **rester mentalement "dans" la table 5** jusqu'au bout — il ne peut pas mettre cette tâche en pause pour s'occuper de la table 6 puis revenir. Ce n'est pas de la mauvaise volonté : il n'a aucun moyen de « sauvegarder » où il en est pour reprendre plus tard.

### Ce que changent les virtual threads

Les virtual threads brisent cette soudure. Ils **séparent deux choses** qu'on croyait inséparables :

- **L'état d'exécution d'une requête** (où on en est dans le code, la pile, les variables locales) → c'est le **virtual thread**, un objet sur le heap que la JVM sait **détacher** d'un thread système et **rattacher** plus tard à un autre.
- **Le thread plateforme** (un thread système classique, connu du noyau) qui sert d'interface avec le CPU → c'est le **carrier thread**. La JVM en garde un petit nombre (≈ le nombre de cœurs).

**Au restaurant.** Cette fois, le serveur a **le droit de poser sa commande en cours** : il note où il en est sur un ticket, pose le ticket de côté, et va s'occuper d'une autre table. Quand le plat de la première table est prêt, il (ou un collègue) **reprend le ticket** et continue exactement où il s'était arrêté. Le « droit de poser le ticket » — c'est ça que la JVM apporte avec les virtual threads.

Le reste de l'article construit cette idée **pas à pas**.

---

## Étape 0 — Le serveur mono-thread

Imaginons le serveur le plus simple possible : **un seul fil d'exécution**. Il prend une requête, la traite **entièrement**, puis passe à la suivante.

Voilà ce qui se passe avec 3 requêtes simultanées :

![Timeline mono-thread](https://mermaid.ink/img/pako:eNqd0t9LhEAQB_B_Zdh7KVBuSTAUEVzznnq6HrOH9Ry5JX_U7tgVx_3vrT-yLigihWXHme_nQebIdl2JLGRV3R12e6kJbrd5C_a5I1td3OfMA43PPRIakFqrF2wpKvQ6Nqrpa5ItNvYLSODQmJw9XE7xxCajIt5OUUiidRGPMQ4ueN4wPJakpSJEoK4nKBFMb0vLTIo4V8SiDIILvr84kgjbEuwcJFCpVhnzyaTnTLowA-BCEHxnEkACseTHfwGuG9vGcIrxTKemobca55FK1XW4yvjwOoZ094jhivOPu3tQJe3Dq6dXZ9fVnR57X5VkFgKeZcEvgvejIGZhs7m55v8S0kXwhS_-KjCHNagbqUoWHhnt7VbYtSqxknZJ2On0Dgc3wCI?type=png&bgColor=ffffff)

Le serveur ne peut traiter **qu'une seule requête à la fois**. Pire : pendant les 325 ms où il attend la base de données pour la requête A, **il ne fait rien** — mais il ne peut quand même pas s'occuper de B.

Avec 100 requêtes simultanées, la centième attend **33 secondes** avant même que son traitement commence. Inutilisable.

**Au restaurant.** Un seul serveur. Il prend la commande de la table 1, va en cuisine, et **reste planté devant le passe-plat à attendre**. Pendant ce temps, les tables 2, 3, 4… ne sont même pas accueillies. Absurde.

**Verdict :** impensable pour une vraie application web. Il faut pouvoir traiter plusieurs requêtes **en même temps**.

---

## Étape 1 — Les threads classiques (un thread par requête)

À chaque requête, on crée un **nouveau thread** dédié, et tous les threads peuvent travailler **en parallèle**.

![Timeline avec 3 threads parallèles](https://mermaid.ink/img/pako:eNql001rgzAYB_Cv8pBeNlCqyWFURJhbbt0Oq7e5Q9SIYVG3JF03Sr_74kuhtjgGNRefJ-QX8ifZo7wtOApQKdtdXjFlIInTBuy3Mba6eU1RmEUEFP_ccsM1MKXEF28MaFFvpWENr7uKgQe1DpdZlKK320FI_GF1UinOCvC72TBTy8goJgyHl8GE-77pgQuEdIoVRgBPADwHxLMAmQBkDniYA2hTjBGs7dlPYihFI7TuTk6fN_QpXlMbwbB4GkIfI7huZOO46OCLDjlG15d2-2MSZzWZ1tr8SD46pZAyWFCvG442qn3nwcLzjv_uThSmCvDHt5O3slX93Kli9x6IlUfp6g-CzBP4eoJcTdh0RuOOPhLs_9dADqq5qpkoULBHprI33L6QgpfMXnh0OPwCP7n5mw?type=png&bgColor=ffffff)

Cette fois, les trois requêtes finissent à 330 ms — au lieu de 990 ms. Énorme gain : pour quelques utilisateurs, on a divisé par 3 le temps perçu.

### Le problème : un thread coûte cher

Mais un thread classique, c'est lourd. Chaque thread, c'est :

- **~1 Mo de mémoire** allouée pour sa pile d'exécution
- Une **structure noyau** créée par le système d'exploitation
- Un **appel système** coûteux pour le créer et le détruire

Faisons le calcul :

- 1 thread → 1 Mo de RAM
- 1 000 threads → 1 Go de RAM
- **10 000 threads → 10 Go de RAM** ❌ on a explosé la machine !

À 10 000 requêtes simultanées, la machine s'effondre — non pas par manque de puissance de calcul, mais simplement parce qu'on n'a plus de mémoire pour les **stacks** des threads.

**Au restaurant.** Vous embauchez **un serveur par client**. Bonne idée pour la qualité de service… jusqu'au moment où vous avez 1 000 clients et qu'il faut payer 1 000 serveurs. Impayable.

**Verdict :** marche très bien pour quelques requêtes. S'effondre dès qu'on en a beaucoup. **Il faut limiter le nombre de threads.**

---

## Étape 2 — Le pool de threads

Puisqu'on ne peut pas créer de threads à l'infini, on en crée **un nombre fixe, réutilisable** : c'est le **pool de threads**.

Au lieu de créer un thread par requête puis de le jeter, on garde sous la main, disons, **200 threads**. Quand une requête arrive, on lui prête un thread libre du pool. Quand elle a fini, le thread **retourne dans le pool**.

C'est le modèle par défaut de Spring Boot avec Tomcat : un pool de **200 threads** (`server.tomcat.threads.max=200`).

### Le nouveau problème : le pool est un plafond

Avec 1000 requêtes simultanées mais seulement 200 threads dans le pool :

- Les **requêtes 1 à 200** sont traitées tout de suite (0 → 330 ms)
- Les **requêtes 201 à 400** attendent qu'un thread se libère, puis sont traitées (330 → 660 ms)
- Les **requêtes 401 à 600** attendent encore plus longtemps
- ...et ainsi de suite. **800 requêtes patientent** dans une file d'attente.

Le pool fixe **borne le nombre de requêtes traitées simultanément**. Calcul du débit maximum :

> 200 threads ÷ 0,330 seconde par requête = **~600 requêtes par seconde maximum**

Si le trafic dépasse 600 req/s, la file d'attente grandit sans cesse, les temps de réponse explosent.

On pourrait agrandir le pool ? À 1000 threads, on revient au problème mémoire de l'étape 1. **Le pool ne fait que déplacer le plafond, il ne le supprime pas.**

**Au restaurant.** Vous fixez votre équipe à **200 serveurs**. S'il arrive 1000 clients, 800 font la queue dehors. Embaucher plus vous ruine, mais 200 ne suffisent pas au rush.

---

## Le vrai problème de fond

Avant de chercher une meilleure solution, regardons de près **ce que fait un thread pendant qu'il traite une requête**.

![Que fait Thread 1 pendant 330 ms](https://mermaid.ink/img/pako:eNql089rgzAUB_B_JaRXxR9j3RARjEYZjK0Md5o7qIkYFs0WU7pR-r_PxmK3g1BqDl8C773PyyV7WAlCoQdrLnZVU0gFHl_yDgwnfMuhXwbR5hW4be9bZeCX0gp40VUU1Kwjz5JQmcP3sR2N7WGW4acMgxhNE45tgwE4Xn0WqEbSgoCSi68t9S0WTEJ0XuiMC6dSPIvfX2bjeTv5b4ebh_PLby_T03k9BKYZAKQz0hnrxDoTnenY2qsfToeBmnHure5wfOM6Rq-k-KDeyrbt093cMaIaz_38NirBhdS1v0K0WMCLhXSxgE5CkqzRGl0jxIuF5CoBGrClsi0Ygd4eqoa2xw9GaF1suYKHwy_Luwpj?type=png&bgColor=ffffff)

Sur les 330 ms d'une requête :

- ✅ **~5 ms** : le thread **travaille vraiment** (utilise le CPU)
- ❌ **~325 ms** : le thread est **BLOQUÉ**, il attend une réponse réseau

Voilà l'absurdité. Pendant **325 ms sur 330**, le thread **ne fait rien**. Mais pendant qu'il attend :

- Il **occupe toujours sa pile de 1 Mo** de RAM.
- Il **occupe toujours une place dans le pool** de 200.
- Le système d'exploitation le considère comme "occupé", il ne peut servir personne d'autre.

Maintenant zoomons sur le serveur entier. À un instant donné, sous charge, voici l'état des 200 threads du pool :

![État des 200 threads](https://mermaid.ink/img/pako:eNo1zr0KwkAQBOBXGbZRQTAKKUypWFhpoV2axVvJwf3Ey16akHf3IjjVFN_ATPSKRqih3grUqhNclBVGBhyqCtolYTPAZPQxOjBygA2DcigohiBtQElLJxc_uawkgFUlqMCsrrtbS2iwP9Z_90g8snWuCIyJrV_K-nx_bn6ypi15SZ6toWYi7cQv94y8OTulef4CTbs5kg?type=png&bgColor=ffffff)

Sur 200 threads, environ **195 sont bloqués à attendre** une réponse (DB, API…), et seulement **~5 travaillent vraiment** sur le CPU.

Résultat : **le CPU de la machine est utilisé à 5 %**. La machine pourrait traiter beaucoup plus de requêtes — elle a du CPU disponible en pagaille. Mais on est bloqués, non pas par manque de puissance de calcul, mais par **le nombre de threads disponibles**.

**Au restaurant.** Vos **200 serveurs sont tous plantés devant le passe-plat**, immobiles, à attendre que les plats sortent. Aucun ne prend de nouvelle commande. Pendant ce temps, **800 clients attendent à l'entrée**. Vous n'avez pas un problème de nombre de serveurs — vous avez un problème de **serveurs qui restent plantés à attendre au lieu d'aller travailler ailleurs**.

**C'est ÇA, le problème que les virtual threads résolvent.** Retenez bien la formulation : *un thread bloqué en attente d'I/O est une ressource chère qui ne fait rien.*

La question qui ouvre la solution : **et si, quand un thread se met à attendre, on pouvait récupérer la ressource coûteuse pour qu'elle serve quelqu'un d'autre ?**

---

## Étape intermédiaire — Les tentatives asynchrones

Avant les virtual threads, l'industrie a tenté de résoudre ce problème avec la **programmation asynchrone** (`CompletableFuture`, Spring WebFlux, Reactor…).

L'idée : au lieu d'**attendre** la réponse de la base, on **enregistre une fonction à rappeler** quand la réponse arrivera, et on **rend immédiatement le thread**.

Notre endpoint, réécrit en style réactif (WebFlux) :

```java
@GetMapping("/orders/{id}")
public Mono<OrderDetails> getOrder(@PathVariable Long id) {
    return database.findOrderReactive(id)
        .flatMap(order -> database.findCustomerReactive(order)
            .flatMap(customer -> shippingApi.trackReactive(id)
                .map(shipping -> new OrderDetails(order, customer, shipping))));
}
```

**Ça scale** : quelques threads suffisent à servir des milliers de requêtes.

**Mais le prix est lourd** :

- Le code n'est plus **lu de haut en bas** comme une recette. Il devient une **cascade de callbacks** (`flatMap`, `map`, `zip`…).
- Le **débogage** est pénible : les stack traces ne montrent plus le chemin logique.
- Une seule opération bloquante oubliée casse tout discrètement.
- **Tout** doit devenir réactif par contagion : la base de données, les librairies, vos propres méthodes.

On se retrouve devant un **dilemme** :

- 📘 **Code BLOQUANT, simple, lisible** : ✅ facile à lire et déboguer / ❌ ne scale pas
- 📙 **Code ASYNCHRONE, complexe** : ❌ difficile à lire et déboguer / ✅ scale très bien

Pendant 20 ans, il a fallu **choisir un camp**. Les virtual threads suppriment ce dilemme **pour le cas le plus courant** : rendre du code I/O-bound classique scalable sans réécrire en réactif.

> **Note importante.** Le modèle réactif n'est pas mort pour autant. WebFlux/Reactor reste pertinent là où ses propriétés sont vraiment utilisées : streaming, backpressure, flux événementiels long-running (SSE, WebSocket). Mais quand la seule raison de passer à WebFlux était de mieux scaler des endpoints I/O-bound classiques, les virtual threads offrent souvent une alternative plus simple.

**Au restaurant.** Pour éviter que les serveurs n'attendent en cuisine, on change l'organisation. Un serveur prend la commande, la **jette sur un bout de papier** au passe-plat, et **repart immédiatement** prendre une autre commande. Quand le plat est prêt, la cuisine **sonne une cloche**, et **n'importe quel serveur disponible** ramasse le plat. C'est efficace, **mais pour le personnel, suivre le fil de qui mange quoi devient un enfer mental** : c'est l'enfer des callbacks.

---

## Étape 3 — Les virtual threads

### L'idée clé

Reprenons la question : *quand un thread se met à attendre, peut-on récupérer la ressource coûteuse pour qu'elle serve quelqu'un d'autre ?*

Les virtual threads répondent **oui**. Il faut distinguer **deux choses** qu'on confondait jusqu'ici :

**1. Le virtual thread** : l'objet sur le heap qui représente "une requête en cours de traitement", avec sa logique et son état. Il est **très peu coûteux** — typiquement quelques Ko. On peut en avoir **un très grand nombre** — des centaines de milliers, voire des millions.

**2. Le carrier thread** : un **vrai thread plateforme** (avec sa pile native de ~1 Mo) — le contexte schedulable que le noyau peut assigner à un cœur CPU. La JVM en garde **un petit nombre**, **proche du nombre de processeurs disponibles**.

### L'architecture en trois niveaux

![Architecture VTs / Carriers / CPUs](https://mermaid.ink/img/pako:eNqdlWFv2jAQhv_KKf2wL6QldugYokhpSFS2lnYBIk3QDyExTbQQMzusrdrut-8CDhSVScksRfI5fl_f47soL1rII6Z1tEXKH8M4EDmML2cZ4Bgb05nWnfeGA9-xJmCADn0mYZmkacKEhIiBP_DGE-saxleeY_VH3bN5rzsXZ71fa5biI-EbBzQN11kD5FpAyiBmwQq--jcz7X57jFzPH0SwimFkAB4IuxfFiBLBwjzhGVx7-1XfmPpj3bgHXdfBJ0VAVECLgKrALAJTBa3p6empmg83-mYx1GEsixQ1OaAmSP3HIGBbnjdwvD3ibxEkEvJYsCCSIJ9lzpasgXvhpmQ-gkiqItrG1A6EwIsuOW2yW1GwNt0j2eZ-P_nARA-YKDIVSLfOxBuBfTeBu6sfo8H3ibPHw-KmASyDME4ydgSEVgbhSMIZFr_k4EQtlBj8PQc3y-0fMbAF9R72yTbEfrm46L3ONEwUGwqWPMsZrDPwx5tmw1m4vRJIk7lAilesblnlrZUKsS7K6tPtCAIpk4eMFd1aGgQbt01eeF8bJ1re7dZJhTJ_RhlmusDPpHPy2elTYjRkLvhP1jnBflNz_TGJ8rhDV0-NkKdcbN4dWBBl4basc0L_y4IqC9P60nRIJYvFYvHeYlSCOG237bT_bUFWTwe6Xfau23Sa1XVlyk7TbbpWZZ1f5mm1nXPbPdAdvxyf1FbQ2gqztqJVWzGsq7CNXW369LJVRUFqK2hthVlbwfdF77cdq5KE1JfQ-hKzikRraEsmlkESaZ0XLY_x_4H_4YgtgnWaa29vfwF9ITs6?type=png&bgColor=ffffff)

Sur une machine moderne avec 12 cœurs, on a typiquement :

- 🪶 **Des milliers de virtual threads** (sur le heap, quelques Ko chacun)
- 🔧 **~12 carriers** (vrais threads plateforme, ~1 Mo chacun)
- 🖥️ **12 cœurs CPU** physiques

À tout instant : seulement 12 virtual threads s'exécutent **vraiment** (un par carrier, sur un cœur CPU). Les milliers d'autres sont soit "démontés" (en attente d'I/O, état sur le heap), soit prêts à être montés dès qu'un carrier se libère.

### Le mécanisme de démontage / remontage

Un virtual thread s'exécute en étant **"monté" sur un carrier thread**. **Dès que le VT se met à attendre une I/O**, la JVM **démonte** le VT : son état est conservé sur le heap (sous forme de *stack chunks*, JEP 444), et **le carrier devient libre** pour servir un autre virtual thread.

![Séquence démontage / remontage d'un VT](https://mermaid.ink/img/pako:eNptksFqwkAQhl9lyEUFpZbeQhGaRMilCkU89TImoy5kd9PZ3VAQ372zia2ilSCE-fbfb35ySipbU5Imjr4CmYoKhQdG_WlAfhi8NUHviIf3FtmrSrVoPGw3gE7-Z28w7qxngpg0eQTzyOXIrIhnL4_zMs5LwhbG5NGDw9DRAfnfsCKLdIaOoJbHGkPkHrG1PxJH8i2IWdQUaMDEeLHIU9DWeAIX-N4tl3mRpbBXpl6LBY9VPYEZ7BorFQ3MyspZVoejB7uHSKP3FAOf53PtrkFlOlRULN_Xq81yCncrXsleOf2VgUZJ6zSFlsnUMSO7udl2QlwOtDKPK_cXv-74afG3DzhiD_UIb0qIGUU2G9SYWmukynigo4tMKbPt5uL9MXj3PQUD1RB902QkJaa3pG-sPGnpARrsVWwA1YAbydbKx2vIUzJNNLFGVSfpKZEldPz-atpjaHxyPv8AWjHV-g?type=png&bgColor=ffffff)

Le carrier — la ressource chère — **n'est donc jamais bloqué à ne rien faire**.

**Au restaurant.** Voici le **serveur intelligent**. Il prend la commande de la table 1, l'apporte en cuisine, et — au lieu de rester planté devant le passe-plat — il **retourne immédiatement prendre la commande de la table 2**, puis de la table 3. Quand le plat de la table 1 est prêt, **n'importe quel serveur libre** le prend et l'apporte. Résultat : **10 serveurs intelligents** servent **500 tables** sans problème.

### Comparaison sur 330 ms

![Occupation du thread vs carrier pendant 330 ms](https://mermaid.ink/img/pako:eNqdlEFP4zAQhf_KyBwWpLa4iQA1qiolIUgrcVkSetlycOMpiXDjrGMDK8R_x4lDocuCInyI4pm8782zpTyRXHIkAdkI-ZAXTGnIolUFdmWlFhj-XpH5epEVChmH-DJM05-_rhOoseKs0uD7FLbN_Hi9WJEbp2vM-laxuoA0BKuGXaNdvFSY61JWcHn1Vs1iZxMJ-ccgaGk0cANCVrdQS6NgCg0agaDQ9jW2fvO1Ol44e5B5bmps3LcnbYVbimL3rBRWg2I3gx37XbrI2cZMqRIVHLJ7zGFZKm2YAJf5aFjUaHDU5dSZnvSwLkc_q8Bu18VYZuNwj5ctPaf0vT1tg_bS-I_wOrtKUitruuqh1UejlhJ3z_PJZHL0D28K4_Gi5f7vbMKumYaulLqtO7X3J-i-6kuN_msvqZdvbJ7g4OLiNDqNRo1W8g6DA0pp_z5-KLkuAr9-HOVSSNX1PmCiHnOWnPve9DuY9G2ShCb0c4RXP-7pXq0T2ioH67J45zez60vdZ8ntzQyL_RXD6xkzmiQzOpRBRmSLastKToInogvctn8HjhtmhCbPzy-kQUe7?type=png&bgColor=ffffff)

- **Thread classique** : bloqué tout du long, monopolise sa place pendant 330 ms pour 5 ms de travail réel
- **Carrier (avec virtual thread)** : ne travaille que ~5 ms pour cette requête ; les 325 ms d'attente, il sert d'AUTRES requêtes

### Le code

Et voici le plus beau. Le code de notre endpoint **ne change pas du tout** :

```java
@GetMapping("/orders/{id}")
public OrderDetails getOrder(@PathVariable Long id) {
    Order order       = database.findOrder(id);        // ~100 ms
    Customer customer = database.findCustomer(order);  // ~80 ms
    Shipping shipping = shippingApi.track(id);         // ~150 ms
    return new OrderDetails(order, customer, shipping);
}
```

C'est le **code bloquant, simple, lisible** qu'on voulait écrire depuis le début. La seule chose à faire, c'est dire à Spring Boot d'utiliser des virtual threads :

```properties
# application.properties  (Spring Boot 3.2+)
spring.threads.virtual.enabled=true
```

Avec cette unique ligne :

- Chaque requête HTTP est traitée sur un **virtual thread** au lieu d'un thread classique du pool Tomcat
- Quand le code se met à attendre, le virtual thread est démonté, le carrier part servir une autre requête
- On peut traiter **des dizaines de milliers de requêtes simultanées** sur une machine modeste

### Ce qui change concrètement dans votre application

**✅ Ce qui change**

- Votre méthode contrôleur reste bloquante et lisible, mais elle tourne sur un virtual thread
- L'attente réseau/JDBC **immobilise beaucoup moins** les threads plateforme
- Le débit (req/s) peut augmenter massivement sur du code I/O-bound
- Le code reste séquentiel, donc débogable de haut en bas
- `@Async`, `@Scheduled` peuvent profiter des VTs

**⚠️ Ce qui ne change PAS**

- Une requête lente **reste lente** pour l'utilisateur (les VTs ne raccourcissent pas les temps de réponse)
- Une base de données saturée **reste saturée** (le goulot se déplace, il ne disparaît pas)
- Un calcul CPU intensif **consomme toujours du CPU** (les VTs n'ajoutent pas de cœurs)
- Timeouts, bulkheads, rate limiters restent **indispensables** — voire plus encore qu'avant
- `ThreadLocal` peut devenir un problème mémoire (voir limites)

### Pourquoi ça marche

L'idée fondamentale : **on a séparé "représenter une requête en cours" (le virtual thread, pas cher) de "faire tourner du code sur le CPU" (le carrier thread, cher mais peu nombreux)**. La ressource chère n'est plus jamais gaspillée à attendre.

Et surtout : on a **gardé le code bloquant lisible**. Le dilemme de l'étape intermédiaire est résolu — lisible **ET** scalable.

---

## Étape 4 — Les limites des virtual threads

Les virtual threads ne sont pas une formule magique universelle. Voici ce qu'ils **ne** résolvent **pas**.

### Préambule — Les différents sens de "bloqué"

Tout au long de l'article on dit qu'un thread est "bloqué", mais ce mot recouvre **plusieurs situations très différentes** :

**🌐 Attente d'une I/O réseau (socket, JDBC, API)**
- Avec thread plateforme classique : thread immobilisé
- Avec virtual thread : ✅ **VT démonté, carrier libéré** — cas idéal

**🔗 Attente d'une connexion HikariCP**
- Avec thread plateforme classique : thread immobilisé
- Avec virtual thread : ✅ **VT démonté pendant l'attente**

**🔐 Attente d'un lock `java.util.concurrent` (`ReentrantLock`, etc.)**
- Avec thread plateforme classique : thread immobilisé
- Avec virtual thread : ✅ **VT démonté**

**🔒 Attente d'un monitor `synchronized`**
- Avec thread plateforme classique : thread immobilisé
- Avec virtual thread (JDK 21–23) : ⚠️ **pinning**
- Avec virtual thread (JDK 24+) : ✅ **VT démonté** (résolu par JEP 491)

**⚙️ Pinning par appel natif (JNI / FFM bloquant)**
- Avec virtual thread : ❌ **Carrier immobilisé** — cas résiduel non résolu

**💾 Attente d'une I/O fichier régulier (disque)**
- Avec thread plateforme classique : thread immobilisé
- Avec virtual thread : **carrier compensateur** temporaire

**⚡ Calcul CPU sans pause**
- Avec thread plateforme classique : thread occupe son cœur en continu
- Avec virtual thread : identique — le VT monopolise son carrier (rien à démonter)

> **À retenir** : *« bloqué »* ne veut pas dire *« le carrier est immobilisé »*. Pour la majorité des cas (réseau, locks `j.u.c.`, `synchronized` en JDK 24+), le VT se démonte proprement et le carrier reste productif.

### Limite 1 — Le travail CPU-bound n'y gagne rien

Les virtual threads brillent quand un thread **attend**. Mais si un thread **calcule** vraiment (compression, cryptographie, traitement d'image), il n'attend jamais — il utilise le CPU à fond, en continu.

![CPU-bound : pas de gain avec les VTs](https://mermaid.ink/img/pako:eNqlk1FrwjAUhf_KJbI3i1UHjiKF1ikMfNjWupe5h7S52rA0kZigQ_zvi6urjqETd5-Se3K-nAvJhuSKIQnITKhVXlBtII2nElyl3AiMXqekn4VpoZEyGIyjJHl4mgzBA0PzAmHwOPEyZSXrt7JwSt4q69Jmc00XBSQROADUwq4Y15gbriSMnw_dtF3d1Pb9mx0VciUNl3bH7We6FS5QMioNGGUNgqDArEasyU49ih1XsBeujaUC9vE9KLHEC5PHFyfv_JFcc5Tg8mLpBNTghUBtbiXMKZcnBojAc8eSqGol1bYa7XjM6tS-tTQfAr_tMy5E0BiN7nu-31ward4xaPj12ltxZoqgu1g3cyWU_tJ-YeJ_Y5JDktHd8Ayis1j_8MXX-dJ27Yu7t72zvlOTd65CkCYpUZeUMxJsiCncS3PfiuGMWmHIdvsJsfcNrQ?type=png&bgColor=ffffff)

Un virtual thread qui calcule **ne se démonte jamais** (rien ne le bloque). Il monopolise son carrier exactement comme un thread classique. On n'a rien gagné — et on a même ajouté un peu d'overhead de gestion.

**Pour le calcul intensif** : utilisez un pool de threads classiques dimensionné au nombre de cœurs.

```java
ExecutorService cpuPool = Executors.newFixedThreadPool(
    Runtime.getRuntime().availableProcessors()
);
```

**Au restaurant.** Le "serveur intelligent" est génial parce qu'il peut **poser un ticket et aller faire autre chose pendant que la cuisine travaille**. Mais si vous lui demandez d'**éplucher 200 kg de pommes de terre lui-même**, il ne peut pas "poser le ticket" — il doit le faire de bout en bout.

### Limite 2 — Le pinning

Dans certains cas, un virtual thread **ne peut pas être démonté** même s'il attend. Il reste "épinglé" (pinned) à son carrier.

**Statut selon votre version JDK** :

- **JDK 21, 22, 23** : ⚠️ Pinning. Migrer vers `ReentrantLock` les sections critiques contenant de l'I/O, ou monter en JDK 24+
- **JDK 24, 25+** : ✅ Pinning résolu par [JEP 491](https://openjdk.org/jeps/491). `synchronized` peut être utilisé librement avec virtual threads

Pour les **appels JNI/FFM bloquants** : la JVM ne contrôle pas la pile native, elle ne peut pas démonter. **Toujours d'actualité en JDK 25**, mais rare dans une appli web classique.

### Limite 3 — Le goulot d'étranglement se déplace

Les virtual threads suppriment la limite "nombre de threads". Mais du coup, **la prochaine limite apparaît**.

**Avant (threads classiques)** : 200 threads max → 200 requêtes simultanées → on demande max 200 connexions DB. Le pool HikariCP de 50 était peut-être déjà un peu juste, mais le vrai plafond était les 200 threads.

**Après (virtual threads)** : 50 000 requêtes simultanées possibles → 50 000 VTs veulent tous une connexion DB → mais HikariCP n'en a que 50 ! → 49 950 virtual threads attendent une connexion.

Il faut penser à redimensionner ce qui se trouve **en aval** : pool JDBC, limites de débit des API externes, capacité de la base elle-même.

**Au restaurant.** Vous avez résolu le problème des serveurs. Mais maintenant, **c'est la cuisine qui est le goulot** : elle ne peut préparer que 50 plats à la fois. Les virtual threads **révèlent** le vrai goulot suivant.

### Limite 4 — Ne jamais "pooler" les virtual threads

Les virtual threads sont **conçus pour être créés librement et jetés**. Créer un *pool* de virtual threads est un contresens :

```java
// ❌ CONTRESENS — ne jamais faire ça
ExecutorService pool = Executors.newFixedThreadPool(200, Thread.ofVirtual().factory());

// ✅ CORRECT — un nouveau virtual thread par tâche, sans limite artificielle
ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
```

### Limite 5 — `ThreadLocal` et la mémoire

Le `ThreadLocal` sert souvent à stocker des objets coûteux "une fois par thread". Cette logique reposait sur une hypothèse : *« il y aura peu de threads »*. Avec les virtual threads, cette hypothèse devient fausse.

- **Avant** : 200 threads plateforme → **~200 instances** d'`ObjectMapper` — gérable
- **Après** : 100 000 virtual threads simultanés → **100 000 instances** — la mémoire explose

**Solutions** : utiliser un **singleton partagé** pour les objets thread-safe (`ObjectMapper`, `DateTimeFormatter`…), ou **`ScopedValue`** (finalisé en JDK 25, JEP 506) pour les valeurs contextuelles immuables avec portée bornée.

### Limite 6 — Pas pour le temps réel

Les virtual threads sont ordonnancés par la JVM, sans garantie de priorité ni de temps de réponse maximal. Pour du **temps réel strict** (trading haute fréquence, audio, contrôle industriel), il faut des threads classiques avec un contrôle fin de l'ordonnancement.

---

## Étape 5 — Quand utiliser virtual threads ou threads classiques

### La question fondamentale : votre code attend, ou calcule ?

Toute la décision tient en une seule question :

> **Le code que vous voulez exécuter passe-t-il son temps à *attendre* (I/O) ou à *calculer* (CPU) ?**

**Si votre code attend la majorité du temps** (base de données, API, fichier, lock, sleep, réseau)
→ ✅ **Virtual threads**

**Si votre code calcule la majorité du temps** (compression, cryptographie, traitement d'image, ML, maths)
→ ✅ **Threads classiques** (pool de taille ≈ nb de cœurs)

**Si votre code mélange les deux**
→ Les deux modèles **côte à côte**, dans des executors séparés

### Tableau de décision rapide

**🌐 Endpoint HTTP avec calls DB/API** : ✅ Virtual threads (idéal). Threads classiques : pool plafonne.

**⚙️ Calcul CPU pur** (compression, crypto, ML) : ✅ Threads classiques (pool = nb cœurs). Virtual threads : aucun gain.

**🔌 WebSocket / SSE / connexions longues** : ✅ Virtual threads (idéal). Threads classiques : stacks gigantesques.

**📬 Worker Kafka / RabbitMQ** : ✅ Virtual threads (idéal). Threads classiques : bornage par pool.

**⏰ Tâches `@Scheduled` rares** : ✅ ok dans les deux cas.

**🔒 Code avec `synchronized` autour de blocage (JDK 21–23)** : ⚠️ risque de pinning avec VTs. Threads classiques plus prévisibles.

**🔒 Code avec `synchronized` autour de blocage (JDK 24+)** : ✅ Virtual threads idéal (pinning résolu par JEP 491).

**🔧 Code avec appels JNI/FFM bloquants** : threads classiques mieux adaptés. VTs : pinning persistant.

**⏱️ Temps réel / latence garantie** : ✅ Threads classiques (contrôle fin). VTs : pas conçus pour ça.

**🧪 Tests de charge concurrentiels** : ✅ Virtual threads (idéal). Threads classiques : limités en nombre.

### Applications hybrides : utiliser les deux modèles côte à côte

La plupart des vraies applications mélangent **du I/O et du CPU**. La bonne pratique n'est pas « tout virtual » ou « tout classique » : c'est d'avoir **les deux types d'executors en parallèle**.

```java
@Configuration
public class ExecutorConfig {

    // I/O-bound : virtual threads, pas de limite artificielle
    @Bean
    public ExecutorService ioExecutor() {
        return Executors.newVirtualThreadPerTaskExecutor();
    }

    // CPU-bound : pool fixe dimensionné aux cœurs
    @Bean
    public ExecutorService cpuExecutor() {
        return Executors.newFixedThreadPool(
            Runtime.getRuntime().availableProcessors()
        );
    }
}
```

---

## Récapitulatif : l'évolution en synthèse

**Étape 0 — Aucun thread** : 1 requête à la fois. Inutilisable pour le web.

**Étape 1 — Un thread par requête** : quelques milliers max, ~1 Mo × nb requêtes → OOM. Plante sous charge.

**Étape 2 — Pool de threads classiques** : plafonné à la taille du pool (~200). Marche, mais ne scale pas — CPU sous-utilisé.

**Étape intermédiaire — Asynchrone / réactif** : scale, mais code **complexe, illisible, viral**.

**Étape 3 — Virtual threads** : centaines de milliers à millions de requêtes simultanées, ~quelques Ko par requête, code **simple et lisible**. La solution : **scalable ET lisible** ✅

---

## Ce qu'il faut retenir

**1. Le problème de départ** : une application web passe son temps à **attendre** (base de données, API externes), pas à calculer. Sur une requête de 330 ms, le travail CPU réel fait peut-être 5 ms ; le reste est de l'attente pure.

**2. Le problème des threads classiques** : un thread classique coûte cher (~1 Mo de pile). Et quand il **attend une I/O, il est bloqué** : il monopolise sa mémoire et sa place de pool **sans rien faire**. On est limité par le **nombre de threads**, pas par la puissance de la machine — le CPU s'ennuie à 5 % pendant que les requêtes font la queue.

**3. L'idée des virtual threads** : séparer "représenter une requête en cours" (le **virtual thread**, léger, on peut en avoir des millions) de "faire tourner du code sur le CPU" (le **carrier thread**, un vrai thread système, peu nombreux). Quand un virtual thread se met à attendre, il est **démonté** de son carrier, et le carrier part **servir une autre requête**.

**4. Le gain décisif** : on garde le **code bloquant simple et lisible** **tout en** scalant à des dizaines de milliers de requêtes simultanées. En Spring Boot, ça tient en une ligne : `spring.threads.virtual.enabled=true`.

**5. Les limites à connaître** :

- Le **CPU-bound** n'y gagne rien
- Le **pinning** (JNI/FFM, et `synchronized` avant JDK 24) empêche le démontage
- Le **goulot se déplace** : redimensionner ce qui est en aval (pool DB, débit API)
- **Ne pas pooler** les virtual threads
- **`ThreadLocal`** coûte cher avec des millions de threads
- **Pas pour le temps réel** strict

**6. La règle de décision simple** : pose-toi la question — *ce code passe-t-il son temps à **attendre** ou à **calculer** ?*

- Il **attend** → **virtual threads**
- Il **calcule** → **pool de threads classiques** dimensionné au nombre de cœurs

> **L'image à garder.** Le serveur de restaurant qui reste planté devant le passe-plat à attendre le plat, c'est le thread classique bloqué. Le serveur intelligent qui pose son ticket et va servir d'autres tables pendant que la cuisine travaille, c'est le virtual thread qui se démonte. Dans les deux cas le plat met le même temps à cuire — mais dans le second, le personnel n'est jamais immobilisé.

Java a mis 14 ans à rattraper Go, et 37 ans à rattraper Erlang. Mais il l'a fait. Et pour la plupart des applications Java qui passent leur temps à attendre des bases de données et des API, c'est une avancée majeure — qui ne demande qu'une ligne de configuration.

---

## Pour aller plus loin

- [JEP 444 — Virtual Threads](https://openjdk.org/jeps/444) (Java 21, septembre 2023)
- [JEP 491 — Synchronize Virtual Threads without Pinning](https://openjdk.org/jeps/491) (Java 24, mars 2025)
- [JEP 506 — Scoped Values](https://openjdk.org/jeps/506) (Java 25)
- [Spring Boot Reference — Virtual Threads](https://docs.spring.io/spring-boot/reference/features/task-execution-and-scheduling.html#features.task-execution-and-scheduling.virtual-threads)
- [Spring Blog — Runtime efficiency with Spring](https://spring.io/blog/2023/10/16/runtime-efficiency-with-spring/) (position officielle Spring sur MVC + VTs vs WebFlux)
