package com.example.vtbench;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClient;

import java.util.LinkedHashMap;
import java.util.Map;

@Service
public class OrderService {

    private final JdbcTemplate jdbc;
    private final RestClient externalClient;

    public OrderService(JdbcTemplate jdbc, RestClient externalApiClient) {
        this.jdbc = jdbc;
        this.externalClient = externalApiClient;
    }

    /**
     * Récupère une commande. Workflow réaliste :
     *  1. Lecture BDD avec pg_sleep(0.05) => ~50 ms d'attente JDBC bloquante
     *  2. Appel HTTP vers le mock externe => ~100 ms d'attente réseau bloquante
     *
     * Le temps total CPU dans cette méthode est de quelques ms seulement.
     * Les ~150 ms restants sont du temps d'attente pendant lequel un VT
     * peut être démonté pour laisser le carrier servir une autre requête.
     */
    public Map<String, Object> getOrder(Long id) {
        // 1. Lecture BDD avec latence simulée
        Map<String, Object> order = jdbc.queryForMap(
                "SELECT id, customer, amount, pg_sleep(0.05) AS _delay FROM orders WHERE id = ?",
                id
        );

        // 2. Appel HTTP à l'API externe (mock retourne après ~100 ms)
        @SuppressWarnings("unchecked")
        Map<String, Object> shipping = externalClient.get()
                .uri("/shipping/{id}", id)
                .retrieve()
                .body(Map.class);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("id", order.get("id"));
        result.put("customer", order.get("customer"));
        result.put("amount", order.get("amount"));
        result.put("shipping", shipping);
        return result;
    }
}
