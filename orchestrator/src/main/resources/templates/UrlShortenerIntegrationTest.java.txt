package com.agentic.shortener;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest(properties = "shortener.blocked-domains=example.invalid")
@AutoConfigureMockMvc
class UrlShortenerIntegrationTest {
    @Autowired MockMvc mvc;
    @Autowired ObjectMapper json;
    @Autowired UrlShortenerService service;
    @Autowired UrlMappingRepository repository;

    @Test void createsRedirectsPersistsAndFlushesAnalytics() throws Exception {
        String body = mvc.perform(post("/shorten").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"https://8.8.8.8/\",\"ttlSeconds\":60}"))
                .andExpect(status().isCreated()).andReturn().getResponse().getContentAsString();
        String code = json.readTree(body).get("code").asText();
        assertTrue(repository.findByShortCode(code).isPresent());
        mvc.perform(get("/" + code)).andExpect(status().isFound())
                .andExpect(header().string("Location", "https://8.8.8.8/"));
        service.flush();
        mvc.perform(get("/stats/" + code)).andExpect(status().isOk())
                .andExpect(jsonPath("$.clickCount").value(1));
        mvc.perform(get("/health").param("analytics", "true")).andExpect(status().isOk())
                .andExpect(jsonPath("$.bufferedPending").value(0));
    }

    @Test void batchHandlesPartialFailureAndBlocksPrivateAddresses() throws Exception {
        String body = mvc.perform(post("/shorten/batch").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"items\":[{\"url\":\"https://8.8.8.8/\"},{\"url\":\"https://127.0.0.1/\"}]}"))
                .andExpect(status().isOk()).andReturn().getResponse().getContentAsString();
        JsonNode result = json.readTree(body);
        assertEquals(1, result.get("succeeded").asInt());
        assertFalse(result.get("results").get(1).get("ok").asBoolean());
        mvc.perform(post("/shorten").contentType(MediaType.APPLICATION_JSON)
                .content("{\"url\":\"https://8.8.8.8/\",\"ttlSeconds\":2592001}"))
                .andExpect(status().isBadRequest());
        mvc.perform(post("/shorten").contentType(MediaType.APPLICATION_JSON)
                .content("{\"url\":\"https://sub.example.invalid/\"}"))
                .andExpect(status().isBadRequest());
        mvc.perform(post("/shorten").contentType(MediaType.APPLICATION_JSON)
                .content("{\"url\":\"https://192.0.2.1/\"}"))
                .andExpect(status().isBadRequest());
    }
}
