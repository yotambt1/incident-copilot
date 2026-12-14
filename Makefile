DEMO = docker compose -f demo/docker-compose.yml

.PHONY: demo down test break-errors break-latency break-down heal

demo:          ## start the demo stack; board at http://localhost:8080
	$(DEMO) up -d --build

down:
	$(DEMO) down

test:
	pytest -q

break-errors:  ## 30% of checkouts fail -> HighErrorRate
	curl -s -X POST "localhost:8000/chaos?error_rate=0.3"

break-latency: ## +700ms per request -> HighLatencyP95
	curl -s -X POST "localhost:8000/chaos?latency_ms=700"

break-down:    ## stop the service -> ServiceDown
	$(DEMO) stop checkout

heal:
	$(DEMO) start checkout; curl -s -X POST "localhost:8000/chaos"
