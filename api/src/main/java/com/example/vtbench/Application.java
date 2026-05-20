package com.example.vtbench;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.web.client.RestClient;

@SpringBootApplication
public class Application {

    public static void main(String[] args) {
        SpringApplication.run(Application.class, args);
    }

    @Bean
    public RestClient externalApiClient() {
        String url = System.getenv().getOrDefault("EXTERNAL_API_URL", "http://localhost:9000");
        return RestClient.create(url);
    }
}
