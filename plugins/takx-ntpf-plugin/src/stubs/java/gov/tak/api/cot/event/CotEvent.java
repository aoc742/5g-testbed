package gov.tak.api.cot.event;

import java.io.StringReader;
import java.util.Objects;
import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilder;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;
import org.xml.sax.InputSource;

public class CotEvent {
    private final String uid;
    private final String type;
    private final double lat;
    private final double lon;
    private final double hae;
    private final String rawXml;

    public CotEvent(String uid, String type, double lat, double lon, double hae, String rawXml) {
        this.uid = uid;
        this.type = type;
        this.lat = lat;
        this.lon = lon;
        this.hae = hae;
        this.rawXml = rawXml;
    }

    public static CotEvent parse(String xml) {
        Objects.requireNonNull(xml, "CoT XML must not be null");
        try {
            DocumentBuilderFactory factory = DocumentBuilderFactory.newInstance();
            factory.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
            factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
            factory.setXIncludeAware(false);
            factory.setExpandEntityReferences(false);
            DocumentBuilder builder = factory.newDocumentBuilder();
            Document doc = builder.parse(new InputSource(new StringReader(xml)));
            Element eventEl = doc.getDocumentElement();
            if (eventEl == null || !"event".equals(eventEl.getTagName())) {
                throw new IllegalArgumentException("Expected root <event> element in CoT XML");
            }
            String uid = eventEl.getAttribute("uid");
            String type = eventEl.getAttribute("type");
            double lat = 0.0;
            double lon = 0.0;
            double hae = 0.0;
            NodeList points = eventEl.getElementsByTagName("point");
            if (points.getLength() > 0 && points.item(0) instanceof Element pointEl) {
                lat = parseDoubleAttr(pointEl, "lat", 0.0);
                lon = parseDoubleAttr(pointEl, "lon", 0.0);
                hae = parseDoubleAttr(pointEl, "hae", 0.0);
            }
            return new CotEvent(uid, type, lat, lon, hae, xml);
        } catch (IllegalArgumentException e) {
            throw e;
        } catch (Exception e) {
            throw new IllegalArgumentException("Failed to parse CoT XML: " + e.getMessage(), e);
        }
    }

    private static double parseDoubleAttr(Element el, String attr, double fallback) {
        String val = el.getAttribute(attr);
        if (val == null || val.isBlank()) {
            return fallback;
        }
        return Double.parseDouble(val);
    }

    public String getUid() {
        return uid;
    }

    public String getType() {
        return type;
    }

    public double getLat() {
        return lat;
    }

    public double getLon() {
        return lon;
    }

    public double getHae() {
        return hae;
    }

    public String getRawXml() {
        return rawXml;
    }

    @Override
    public String toString() {
        return rawXml;
    }
}
