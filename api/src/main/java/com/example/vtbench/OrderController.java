package com.example.vtbench;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

@RestController
@RequestMapping("/api/orders")
public class OrderController {

    private final OrderService service;

    public OrderController(OrderService service) {
        this.service = service;
    }

    /**
     * Endpoint testé. Simule une vraie API :
     *  - 1 lecture en BDD avec latence simulée (~50 ms via pg_sleep)
     *  - 1 appel HTTP à une API externe (mock, ~100 ms)
     * Total attendu par requête : ~150 ms d'I/O.
     */
    @GetMapping("/{id}")
    public Map<String, Object> getOrder(@PathVariable Long id) {
        return service.getOrder(id);
    }

    /**
     * Endpoint pour vérifier sur quel type de thread on tourne.
     * Utile pour confirmer la config activée.
     */
    @GetMapping("/thread-info")
    public Map<String, Object> threadInfo() {
        Thread current = Thread.currentThread();
        return Map.of(
                "threadName", current.getName(),
                "isVirtual", current.isVirtual(),
                "threadId", current.threadId()
        );
    }
}
