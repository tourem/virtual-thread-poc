import http from 'k6/http';
import { check } from 'k6';

/**
 * Test de montée en charge progressive sur GET /api/orders/:id
 *
 * Le profil de charge va de 0 à 500 utilisateurs virtuels concurrents,
 * en passant par les paliers clés :
 *   - 100 VUs : bien en dessous des 200 threads Tomcat
 *   - 200 VUs : pile à la limite du pool en mode classic
 *   - 300 VUs : au-delà de la limite → file d'attente en classic
 *   - 500 VUs : largement au-delà → différence dramatique attendue
 *
 * En mode classic : la latence explose dès qu'on dépasse 200 VUs,
 * car les requêtes en surplus attendent qu'un thread se libère.
 * En mode virtual : le débit suit la concurrence (limité par DB/API aval).
 */
export const options = {
    scenarios: {
        load: {
            executor: 'ramping-vus',
            startVUs: 0,
            stages: [
                { duration: '20s', target: 50 },    // warmup
                { duration: '30s', target: 100 },   // palier 100
                { duration: '30s', target: 200 },   // palier 200 (limite classique)
                { duration: '30s', target: 300 },   // palier 300 (au-delà)
                { duration: '30s', target: 500 },   // palier 500
                { duration: '60s', target: 500 },   // soutien à 500
                { duration: '10s', target: 0 },     // descente
            ],
            gracefulRampDown: '10s',
        },
    },
    // Stats détaillées dans le résumé final
    summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(50)', 'p(95)', 'p(99)'],
    // Pas de seuils bloquants pour le bench (on veut les données quoi qu'il arrive)
    thresholds: {},
};

const API_URL = __ENV.API_URL || 'http://localhost:8080';

export default function () {
    const orderId = Math.floor(Math.random() * 10000) + 1;
    const res = http.get(`${API_URL}/api/orders/${orderId}`, {
        timeout: '30s',
        tags: { endpoint: 'get_order' },
    });

    check(res, {
        'status is 200': (r) => r.status === 200,
        'response has order id': (r) => r.body && r.body.includes('id'),
    });
}

// Hook de fin de test : k6 écrira automatiquement le résumé JSON
// via --summary-export passé en ligne de commande
