# Stage 1 : build avec Maven + JDK 21
FROM maven:3.9-eclipse-temurin-21 AS builder
WORKDIR /build
COPY pom.xml .
# Cache des dépendances
RUN mvn dependency:go-offline -B
COPY src ./src
RUN mvn package -DskipTests -B

# Stage 2 : runtime JDK 21 (et non JRE) pour disposer de `jcmd`,
# necessaire au Native Memory Tracking pendant le bench.
FROM eclipse-temurin:21-jdk
WORKDIR /app
COPY --from=builder /build/target/*.jar app.jar

# Heap fixe a 512 Mo pour comparaison fair entre profils.
# NativeMemoryTracking=summary : permet a `jcmd VM.native_memory summary`
# de rapporter la memoire native par categorie (dont les piles de threads).
# Overhead CPU mesure ~5%, acceptable pour ce bench.
ENV JAVA_OPTS="-Xms512m -Xmx512m -XX:+UseG1GC -XX:+ExitOnOutOfMemoryError -XX:NativeMemoryTracking=summary"

EXPOSE 8080

ENTRYPOINT exec java $JAVA_OPTS -jar app.jar
