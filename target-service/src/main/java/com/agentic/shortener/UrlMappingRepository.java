package com.agentic.shortener;

import java.util.Optional;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.transaction.annotation.Transactional;

public interface UrlMappingRepository extends JpaRepository<UrlMapping, Long> {
    Optional<UrlMapping> findByShortCode(String shortCode);
    @Modifying
    @Transactional
    @Query("update UrlMapping u set u.clickCount = u.clickCount + :count where u.shortCode = :code")
    int addClicks(@Param("code") String code, @Param("count") long count);
}
