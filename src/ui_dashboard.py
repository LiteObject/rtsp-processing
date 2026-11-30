"""
Real-time Streamlit dashboard for RTSP processing monitoring.
"""
import glob
import html
import os
import re
import sys
import time
from datetime import datetime

import streamlit as st

# Add the parent directory to Python path for absolute imports
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

try:
    # Try relative import first (when running as module)
    from .config import Config
    from .event_broadcaster import broadcaster
    from .event_schema import EventType, get_image_path
except ImportError:
    # Fall back to absolute import (when running as script)
    from src.config import Config
    from src.event_broadcaster import broadcaster
    from src.event_schema import EventType, get_image_path


def apply_custom_css():
    """Apply X.AI-inspired modern CSS styling."""
    st.markdown("""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap');
    
    /* Global font and body styling */
    html, body, [class*="css"] {
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
        background-color: #fafafa !important;
        color: #111827 !important;
    }
    
    /* Main container styling */
    .main .block-container {
        padding-top: 2rem;
        padding-bottom: 2rem;
        max-width: 1200px;
    }
    
    /* Clean metric cards */
    .metric-card {
        background: white;
        padding: 1.5rem;
        border-radius: 8px;
        color: #111827;
        text-align: center;
        margin: 0.75rem 0;
        border: 1px solid #e5e7eb;
        transition: all 0.2s ease;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.1);
    }
    
    .metric-card:hover {
        border-color: #d1d5db;
        box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1);
    }
    
    .metric-value {
        font-size: 2.5rem;
        font-weight: 700;
        margin: 0;
        color: #111827;
        line-height: 1.2;
    }
    
    .metric-label {
        font-size: 0.875rem;
        color: #6b7280;
        margin: 0.5rem 0 0 0;
        font-weight: 500;
        text-transform: uppercase;
        letter-spacing: 0.05em;
    }
    
    /* Clean status indicators */
    .status-card {
        background: white;
        padding: 1rem 1.5rem;
        border-radius: 8px;
        margin: 0.75rem 0;
        border: 1px solid #e5e7eb;
        transition: all 0.2s ease;
        position: relative;
    }
    
    .status-card:hover {
        border-color: #d1d5db;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.1);
    }
    
    .status-active {
        border-left: 4px solid #10b981;
        background: #f0fdf4;
    }
    
    .status-warning {
        border-left: 4px solid #f59e0b;
        background: #fffbeb;
    }
    
    .status-error {
        border-left: 4px solid #ef4444;
        background: #fef2f2;
    }
    
    .status-card h4 {
        margin: 0 0 0.25rem 0;
        font-size: 0.875rem;
        font-weight: 600;
        color: #111827;
    }
    
    .status-card p {
        margin: 0;
        font-size: 0.75rem;
        color: #6b7280;
        font-weight: 400;
    }
    
    /* Modern event cards */
    .event-card {
        background: white;
        padding: 1rem;
        border-radius: 8px;
        margin: 0.5rem 0;
        border: 1px solid #e5e7eb;
        transition: all 0.2s ease;
        font-size: 0.875rem;
    }
    
    .event-card:hover {
        border-color: #d1d5db;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.1);
    }
    
    .event-detection { border-left: 4px solid #10b981; }
    .event-notification { border-left: 4px solid #3b82f6; }
    .event-image { border-left: 4px solid #f59e0b; }
    .event-analysis { border-left: 4px solid #8b5cf6; }
    
    .event-card strong {
        color: #111827;
        font-weight: 600;
    }
    
    .event-card small {
        color: #6b7280;
        font-size: 0.75rem;
    }
    
    .event-card em {
        color: #6b7280;
        font-style: normal;
        font-size: 0.8rem;
    }
    
    /* Clean header */
    .main-header {
        background: white;
        padding: 2rem;
        border-radius: 8px;
        color: #111827;
        text-align: center;
        margin-bottom: 2rem;
        border: 1px solid #e5e7eb;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.1);
    }
    
    .main-header h1 {
        margin: 0 0 0.5rem 0;
        font-size: 2rem;
        font-weight: 700;
        color: #111827;
        letter-spacing: -0.025em;
    }
    
    .main-header p {
        margin: 0;
        color: #6b7280;
        font-size: 1rem;
        font-weight: 400;
    }
    
    /* Clean buttons */
    .stButton > button {
        background: white !important;
        border: 1px solid #d1d5db !important;
        border-radius: 6px !important;
        padding: 0.5rem 1rem !important;
        font-weight: 500 !important;
        color: #374151 !important;
        transition: all 0.2s ease !important;
        font-size: 0.875rem !important;
        font-family: 'Inter', sans-serif !important;
    }
    
    .stButton > button:hover {
        background: #f9fafb !important;
        border-color: #9ca3af !important;
        box-shadow: 0 1px 2px rgba(0, 0, 0, 0.1) !important;
    }
    
    .stButton > button:focus {
        outline: 2px solid #3b82f6 !important;
        outline-offset: 2px !important;
    }
    
    /* Auto-refresh indicator */
    .refresh-indicator {
        position: fixed;
        top: 20px;
        right: 20px;
        background: #111827;
        color: white;
        padding: 0.5rem 0.75rem;
        border-radius: 6px;
        font-size: 0.75rem;
        font-weight: 500;
        z-index: 1000;
        box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1);
        border: 1px solid #374151;
    }
    
    /* Headers and text styling */
    h1, h2, h3, h4, h5, h6 {
        color: #111827 !important;
        font-weight: 600 !important;
        letter-spacing: -0.025em !important;
    }
    
    /* Success/info/warning styling */
    .stSuccess, .stInfo, .stWarning {
        border-radius: 6px !important;
        border: 1px solid !important;
    }
    
    .stSuccess {
        background: #f0fdf4 !important;
        border-color: #bbf7d0 !important;
        color: #166534 !important;
    }
    
    .stInfo {
        background: #eff6ff !important;
        border-color: #bfdbfe !important;
        color: #1e40af !important;
    }
    
    .stWarning {
        background: #fffbeb !important;
        border-color: #fed7aa !important;
        color: #9a3412 !important;
    }
    
    /* Clean dividers */
    hr {
        border: none !important;
        height: 1px !important;
        background: #e5e7eb !important;
        margin: 2rem 0 !important;
    }
    
    /* Image styling */
    .stImage > div {
        border-radius: 8px;
        overflow: hidden;
        border: 1px solid #e5e7eb;
    }
    
    /* Caption styling */
    .stImage figcaption, [data-testid="caption"] {
        font-size: 0.75rem !important;
        color: #6b7280 !important;
        font-weight: 400 !important;
        padding-top: 0.5rem !important;
    }
    
    /* Clean checkboxes */
    .stCheckbox label {
        font-size: 0.875rem !important;
        color: #374151 !important;
        font-weight: 500 !important;
    }
    
    /* Footer styling */
    .footer-text {
        text-align: center;
        color: #9ca3af;
        font-size: 0.875rem;
        margin-top: 2rem;
        padding: 1rem;
        border-top: 1px solid #e5e7eb;
    }
    </style>
    """, unsafe_allow_html=True)


@st.cache_data(ttl=1)  # Reduced cache time for more responsive updates
def get_cached_events():
    """Get events with caching to improve performance."""
    return broadcaster.get_recent_events(100)


def format_log_line_with_friendly_time(log_line):
    """Convert log line timestamp to friendly 12-hour format."""
    # Pattern to match log timestamp: YYYY-MM-DD HH:MM:SS,mmm
    timestamp_pattern = r'^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}),(\d{3})'

    match = re.match(timestamp_pattern, log_line)
    if match:
        date_part = match.group(1)
        time_part = match.group(2)
        milliseconds = match.group(3)

        try:
            # Parse the datetime
            dt = datetime.strptime(
                f"{date_part} {time_part}", "%Y-%m-%d %H:%M:%S")

            # Format to friendly 12-hour time
            friendly_time = dt.strftime("%b %d, %I:%M:%S %p")

            # Replace the original timestamp with friendly one
            return log_line.replace(f"{date_part} {time_part},{milliseconds}", friendly_time)
        except ValueError:
            # If parsing fails, return original line
            return log_line

    return log_line


def format_datetime_friendly(dt):
    """Convert datetime object to friendly 12-hour format."""
    if dt is None:
        return "None"
    # Format to friendly 12-hour time (e.g., "6:45:30 PM")
    return dt.strftime("%I:%M:%S %p").lstrip('0')


def check_background_service_status():
    """Check if background processing service appears to be running."""
    # Method 1: Check for recent events (within last 2 minutes - reduced for faster detection)
    events = broadcaster.get_recent_events(10)
    if events:
        recent_events = [e for e in events if (
            datetime.now() - e['timestamp']).total_seconds() < 120]  # 2 minutes
        if len(recent_events) > 0:
            return True

    # Method 2: Check for recent log file activity (within last 1 minute)
    log_file = "logs/rtsp_processing.log"
    if os.path.exists(log_file):
        try:
            # Check if log file was modified recently
            last_modified = os.path.getmtime(log_file)
            time_since_modified = time.time() - last_modified
            if time_since_modified < 60:  # 1 minute
                return True

            # Method 3: Check for recent log entries
            with open(log_file, 'r', encoding='utf-8') as f:
                lines = f.readlines()[-5:]  # Last 5 lines

            for line in lines:
                # Look for recent log entries
                timestamp_pattern = r'^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}),(\d{3})'
                match = re.match(timestamp_pattern, line)
                if match:
                    try:
                        date_part = match.group(1)
                        time_part = match.group(2)
                        log_dt = datetime.strptime(
                            f"{date_part} {time_part}", "%Y-%m-%d %H:%M:%S")

                        # Check if log entry is within last 1 minute
                        time_diff = (datetime.now() - log_dt).total_seconds()
                        if time_diff < 60:  # 1 minute
                            return True
                    except ValueError:
                        continue
        except (IOError, OSError, UnicodeDecodeError):
            pass

    return False


def show_enhanced_system_status():
    """Show enhanced system status indicators with better styling."""
    st.markdown("### 🖥️ System Status")

    col1, col2, col3 = st.columns(3)

    with col1:
        # Check recent events for activity
        events = broadcaster.get_recent_events(10)
        recent_events = []
        for e in events:
            try:
                ts = e['timestamp']
                # Handle both datetime objects and ISO strings
                if isinstance(ts, str):
                    ts = datetime.fromisoformat(ts)
                time_diff = (datetime.now() - ts).total_seconds()
                if time_diff < 300:  # 5 minutes
                    recent_events.append(e)
            except (TypeError, ValueError, KeyError):
                continue

        if recent_events:
            st.markdown("""
            <div class="status-card status-active">
                <h4>🟢 Event System</h4>
                <p>Active • {} recent events</p>
            </div>
            """.format(len(recent_events)), unsafe_allow_html=True)
        else:
            st.markdown("""
            <div class="status-card status-warning">
                <h4>🟡 Event System</h4>
                <p>Idle • No recent activity</p>
            </div>
            """, unsafe_allow_html=True)

    with col2:
        # Check background service
        background_active = check_background_service_status()
        if background_active:
            st.markdown("""
            <div class="status-card status-active">
                <h4>🟢 Background Service</h4>
                <p>Running • Processing RTSP</p>
            </div>
            """, unsafe_allow_html=True)
        else:
            st.markdown("""
            <div class="status-card status-error">
                <h4>🔴 Background Service</h4>
                <p>Not Detected • <small>Run with --with-ui</small></p>
            </div>
            """, unsafe_allow_html=True)

    with col3:
        # Show last detection status
        detection_events = [
            e for e in events if e.get('type') == EventType.DETECTION.value]
        if detection_events:
            last_detection = detection_events[-1]
            status = last_detection.get('data', {}).get('status', 'unknown')
            if status in ['person_detected', 'person_confirmed']:
                st.markdown("""
                <div class="status-card status-active">
                    <h4>👤 Last Detection</h4>
                    <p>Person Detected</p>
                </div>
                """, unsafe_allow_html=True)
            else:
                st.markdown("""
                <div class="status-card status-warning">
                    <h4>👁️ Last Detection</h4>
                    <p>No Person</p>
                </div>
                """, unsafe_allow_html=True)
        else:
            st.markdown("""
            <div class="status-card status-warning">
                <h4>❓ Last Detection</h4>
                <p>Unknown</p>
            </div>
            """, unsafe_allow_html=True)


def format_event_for_display(event):
    """Format an event for user-friendly display."""
    timestamp = format_datetime_friendly(event['timestamp'])
    event_type = event['type']
    data = event.get('data', {})

    if event_type == EventType.DETECTION.value:
        status = data.get('status', 'unknown')
        method = data.get('method', 'Unknown')
        if status == 'person_detected':
            return f"👤 **Person Detected** via {method} at {timestamp}"
        elif status == 'person_confirmed':
            return f"✅ **Person Confirmed** via {method} at {timestamp}"
        else:
            return f"👁️ No person detected via {method} at {timestamp}"

    elif event_type == EventType.IMAGE.value:
        filepath = get_image_path(data)
        filename = os.path.basename(filepath) if filepath else 'Unknown'
        return f"📸 **Image Captured**: {filename} at {timestamp}"

    elif event_type == EventType.ANALYSIS.value:
        description = data.get('description', 'No description')
        return f"🧠 **AI Analysis**: {description} at {timestamp}"

    elif event_type == EventType.NOTIFICATION.value:
        success = data.get('success', False)
        message = data.get('message', 'No message')
        target = data.get('target', 'Unknown')
        status_icon = "✅" if success else "❌"
        return f"{status_icon} **Notification** to {target}: {message} at {timestamp}"

    else:
        return f"ℹ️ **{event_type.title()}** at {timestamp}"


def show_enhanced_metrics(events):
    """Show enhanced metrics with custom styling."""
    st.markdown("### 📊 System Metrics")

    detections = [e for e in events if e['type'] == EventType.DETECTION.value]
    images = [e for e in events if e['type'] == EventType.IMAGE.value]
    person_confirmed = [e for e in detections if e['data'].get(
        'status') == 'person_confirmed']
    notifications = [
        e for e in events if e['type'] == EventType.NOTIFICATION.value]
    successful_notifications = [
        e for e in notifications if e['data'].get('success', False)]

    col1, col2, col3, col4 = st.columns(4)

    with col1:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-value">{len(detections)}</div>
            <div class="metric-label">🔍 Total Detections</div>
        </div>
        """, unsafe_allow_html=True)

    with col2:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-value">{len(person_confirmed)}</div>
            <div class="metric-label">👤 Persons Confirmed</div>
        </div>
        """, unsafe_allow_html=True)

    with col3:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-value">{len(images)}</div>
            <div class="metric-label">📸 Images Captured</div>
        </div>
        """, unsafe_allow_html=True)

    with col4:
        success_rate = (len(successful_notifications) /
                        len(notifications) * 100) if notifications else 0
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-value">{success_rate:.0f}%</div>
            <div class="metric-label">📢 Notification Success</div>
        </div>
        """, unsafe_allow_html=True)


def show_enhanced_events(events):
    """Show events with enhanced styling."""
    if not events:
        st.info("🔄 Waiting for events... Start background processing to see activity.")
        return

    # Show recent events with enhanced styling
    for event in events[-15:]:  # Show last 15 events
        timestamp = html.escape(format_datetime_friendly(event['timestamp']))
        event_type = event['type']
        data = event.get('data', {})

        # Determine card style and content based on event type
        if event_type == EventType.DETECTION.value:
            status = data.get('status', 'unknown')
            default_method = 'LLM' if status in (
                'person_confirmed', 'person_not_confirmed') else 'YOLO'
            method = html.escape(str(data.get('method') or default_method))
            if status in ['person_detected', 'person_confirmed']:
                icon = "✅" if status == 'person_confirmed' else "👤"
                st.markdown(f"""
                <div class="event-card event-detection">
                    <strong>{icon} Person Detection</strong><br>
                    <small>Method: {method} • {timestamp}</small>
                </div>
                """, unsafe_allow_html=True)
            else:
                st.markdown(f"""
                <div class="event-card">
                    <strong>👁️ No Detection</strong><br>
                    <small>Method: {method} • {timestamp}</small>
                </div>
                """, unsafe_allow_html=True)

        elif event_type == EventType.IMAGE.value:
            filepath = get_image_path(data)
            filename = os.path.basename(filepath) if filepath else 'Unknown'
            title = ('Person Detected'
                     if data.get('status') == 'detected' else 'Image Captured')
            st.markdown(f"""
            <div class="event-card event-image">
                <strong>📸 {title}</strong><br>
                <small>{html.escape(filename)} • {timestamp}</small>
            </div>
            """, unsafe_allow_html=True)

        elif event_type == EventType.NOTIFICATION.value:
            success = data.get('success', False)
            message = str(data.get('message', 'No message'))
            target = html.escape(str(data.get('target', 'Unknown')))
            icon = "✅" if success else "❌"
            preview = html.escape(message[:50]) + \
                ('...' if len(message) > 50 else '')
            st.markdown(f"""
            <div class="event-card event-notification">
                <strong>{icon} Notification</strong><br>
                <small>To: {target} • {timestamp}</small><br>
                <em>"{preview}"</em>
            </div>
            """, unsafe_allow_html=True)

        elif event_type == EventType.ANALYSIS.value:
            description = str(data.get('description', 'No description'))
            failed = data.get('status') == 'error'
            title = 'AI Analysis Failed' if failed else 'AI Analysis'
            preview = html.escape(description[:100]) + \
                ('...' if len(description) > 100 else '')
            st.markdown(f"""
            <div class="event-card event-analysis">
                <strong>🧠 {title}</strong><br>
                <small>{timestamp}</small><br>
                <em>"{preview}"</em>
            </div>
            """, unsafe_allow_html=True)

        else:
            st.markdown(f"""
            <div class="event-card">
                <strong>ℹ️ {html.escape(str(event_type).title())}</strong><br>
                <small>{timestamp}</small>
            </div>
            """, unsafe_allow_html=True)


def main():
    """Enhanced main dashboard function."""
    st.set_page_config(
        page_title="🔒 RTSP Security Monitor",
        layout="wide",
        initial_sidebar_state="collapsed",
        page_icon="🔒"
    )

    # Apply custom CSS
    apply_custom_css()

    # Enhanced header
    st.markdown("""
    <div class="main-header">
        <h1>🔒 RTSP Security Monitor</h1>
        <p>Real-time video processing with AI-powered person detection</p>
    </div>
    """, unsafe_allow_html=True)

    # Auto-refresh indicator
    if st.session_state.get('auto_refresh', True):
        st.markdown("""
        <div class="refresh-indicator">
            🔄 Auto-refresh: ON
        </div>
        """, unsafe_allow_html=True)

    # Enhanced system status
    show_enhanced_system_status()

    st.markdown("---")  # Separator line

    background_active = check_background_service_status()
    if not background_active:
        st.warning(
            "⚠️ Background processing not detected - Run `python -m src.app --with-ui` for full functionality")

        # Show helpful debug info in an expander
        with st.expander("🔍 Debug Info - Click to expand"):
            st.write("**Checking for background service activity...**")

            # Check events
            events = broadcaster.get_recent_events(5)
            st.write(f"Recent events in broadcaster: {len(events)}")

            # Check log file
            log_file = "logs/rtsp_processing.log"
            if os.path.exists(log_file):
                last_modified = os.path.getmtime(log_file)
                time_since_modified = time.time() - last_modified
                st.write(
                    f"Log file last modified: {time_since_modified:.1f} seconds ago")

                # Show last few log lines
                try:
                    with open(log_file, 'r', encoding='utf-8') as f:
                        lines = f.readlines()[-3:]
                    st.write("**Last 3 log entries:**")
                    for line in lines:
                        st.code(line.strip())
                except Exception:
                    st.write("Could not read log file")
            else:
                st.write("Log file does not exist")

            st.write("*Status updates every 2 seconds with auto-refresh*")

    # Auto-refresh toggle
    if 'auto_refresh' not in st.session_state:
        st.session_state.auto_refresh = True
    if 'last_event_count' not in st.session_state:
        st.session_state.last_event_count = 0
    if 'last_event_timestamp' not in st.session_state:
        st.session_state.last_event_timestamp = None

    # Control panel
    col1, col2, col3 = st.columns([1, 1, 4])
    with col1:
        if st.button("🔄 Refresh"):
            st.rerun()
    with col2:
        auto_refresh_enabled = st.checkbox(
            "Auto-refresh (event-driven)", value=st.session_state.auto_refresh)
        st.session_state.auto_refresh = auto_refresh_enabled

    # Event-driven auto-refresh
    if st.session_state.auto_refresh:
        # Get fresh events (bypass cache for this check)
        current_events = broadcaster.get_recent_events(100)
        current_event_count = len(current_events)

        # Check both count and latest event timestamp for changes
        latest_event_timestamp = current_events[-1]['timestamp'] if current_events else None

        # Initialize session state on first run
        if st.session_state.last_event_count == 0 and st.session_state.last_event_timestamp is None:
            st.session_state.last_event_count = current_event_count
            st.session_state.last_event_timestamp = latest_event_timestamp
            st.info(
                f"🔄 Dashboard initialized with {current_event_count} events")

        # Detect new events by count OR timestamp change
        has_new_events = (
            current_event_count != st.session_state.last_event_count or
            latest_event_timestamp != st.session_state.last_event_timestamp
        )

        if has_new_events:
            # New events detected - update state and refresh after a delay
            st.success(
                f"🔄 New events detected! Refreshing... ({current_event_count} total events)")
            # Show what changed for debugging
            if current_event_count != st.session_state.last_event_count:
                st.info(
                    f"Event count changed: {st.session_state.last_event_count} → {current_event_count}")
            if latest_event_timestamp != st.session_state.last_event_timestamp:
                st.info(f"Latest event timestamp changed")

            # Update session state BEFORE refresh to prevent infinite loop
            st.session_state.last_event_count = current_event_count
            st.session_state.last_event_timestamp = latest_event_timestamp

            # Clear cache to ensure fresh data on next load
            st.cache_data.clear()
            # Small delay to show the message, then refresh
            st.html("""
            <script>
            setTimeout(function() {
                window.location.reload();
            }, 1500);  // 1.5 second delay to show the message and prevent rapid reloads
            </script>
            """)
        else:
            # No new events - show monitoring status and check periodically
            st.caption(
                f"🔄 Monitoring for new events... ({current_event_count} total events)")
            st.html("""
            <script>
            setTimeout(function() {
                window.location.reload();
            }, 3000);  // Check every 3 seconds when no new events (reduced frequency)
            </script>
            """)

    # Get recent events
    events = get_cached_events()

    # Enhanced metrics
    show_enhanced_metrics(events)

    st.markdown("---")

    # Main content area
    left_col, right_col = st.columns([2, 1])

    # Images section
    with left_col:
        st.subheader("📸 Latest Captures")

        # Get latest images from filesystem
        images_dir = Config.IMAGES_DIR
        if os.path.exists(images_dir):
            image_files = glob.glob(f"{images_dir}/*.jpg")
            if image_files:
                latest_images = sorted(
                    image_files, key=os.path.getmtime, reverse=True)[:4]

                if latest_images:
                    img_cols = st.columns(2)
                    for i, img_path in enumerate(latest_images):
                        with img_cols[i % 2]:
                            try:
                                timestamp = datetime.fromtimestamp(
                                    os.path.getmtime(img_path))
                                filename = os.path.basename(img_path)
                                # is_detected = "_Detected" in filename

                                # if is_detected:
                                #     st.success(f"✅ Person Detected")

                                st.image(
                                    img_path, caption=f"{filename}\n{format_datetime_friendly(timestamp)}")
                            except (OSError, IOError) as e:
                                st.error(f"Error loading image: {e}")
                else:
                    st.info("No images captured yet")
            else:
                st.info("No images found in images directory")
        else:
            st.info("Images directory not found")

    # Events and logs section
    with right_col:
        st.markdown("### 📋 Live Events")
        show_enhanced_events(events)

    # Footer
    st.markdown("---")
    st.markdown("""
    <div class="footer-text">
        🔒 RTSP Security Monitor • Real-time AI Processing • Last updated: {}
    </div>
    """.format(datetime.now().strftime("%I:%M:%S %p")), unsafe_allow_html=True)


if __name__ == "__main__":
    main()
