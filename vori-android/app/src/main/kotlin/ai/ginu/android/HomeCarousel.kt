package ai.ginu.android

import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorMatrix
import android.graphics.ColorMatrixColorFilter
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.PorterDuff
import android.graphics.PorterDuffXfermode
import android.graphics.RenderEffect
import android.graphics.Shader
import android.os.Build
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewGroup
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.ImageView
import android.widget.TextView
import androidx.annotation.DrawableRes
import androidx.annotation.StringRes

/** One carousel slide: the photo, its pre-blurred twin for Android 10/11, and the caption. */
class Slide(@DrawableRes val photo: Int, @DrawableRes val blurred: Int, @StringRes val caption: Int)

val homeSlides = listOf(
    Slide(R.drawable.ginu_carousel_desk, R.drawable.ginu_carousel_desk_blur, R.string.home_caption_desk),
    Slide(R.drawable.ginu_carousel_sea, R.drawable.ginu_carousel_sea_blur, R.string.home_caption_sea),
    Slide(R.drawable.ginu_carousel_kitchen, R.drawable.ginu_carousel_kitchen_blur, R.string.home_caption_kitchen),
    Slide(R.drawable.ginu_carousel_garden, R.drawable.ginu_carousel_garden_blur, R.string.home_caption_garden),
)

/**
 * The photo, faded out toward the bottom. The mockup's CSS mask plus a soft
 * dark wash for caption legibility; drawn in one offscreen layer so the fade
 * is true transparency, letting the ambient layer behind show through.
 */
internal class FadedPhotoView(context: Context) : ImageView(context) {
    private val maskPaint = Paint().apply { xfermode = PorterDuffXfermode(PorterDuff.Mode.DST_IN) }
    private val washPaint = Paint().apply { xfermode = PorterDuffXfermode(PorterDuff.Mode.SRC_ATOP) }

    init { scaleType = ScaleType.CENTER_CROP }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        val hf = h.toFloat()
        maskPaint.shader = LinearGradient(
            0f, 0f, 0f, hf,
            intArrayOf(Color.BLACK, Color.BLACK, argb(.85f), argb(.55f), argb(.25f), argb(.07f), Color.TRANSPARENT),
            floatArrayOf(0f, .22f, .38f, .54f, .70f, .84f, .96f), Shader.TileMode.CLAMP,
        )
        washPaint.shader = LinearGradient(
            0f, 0f, 0f, hf,
            intArrayOf(black(.35f), Color.TRANSPARENT, Color.TRANSPARENT, black(.25f), black(.35f)),
            floatArrayOf(0f, .12f, .30f, .60f, 1f), Shader.TileMode.CLAMP,
        )
    }

    override fun onDraw(canvas: Canvas) {
        val layer = canvas.saveLayer(0f, 0f, width.toFloat(), height.toFloat(), null)
        super.onDraw(canvas)
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), washPaint)
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), maskPaint)
        canvas.restoreToCount(layer)
    }

    private fun argb(a: Float) = Color.argb((a * 255).toInt(), 0, 0, 0)
    private fun black(a: Float) = argb(a)
}

/**
 * The ambient copy, with its top edge feathered. CSS blur softens an element's
 * own edge; a clamped [RenderEffect] does not, which would leave a visible
 * seam where this layer starts behind the faded photo. The view is drawn
 * flipped (scaleY = -1), so its local bottom is the seam; the feather is
 * painted before the blur effect, which then softens it further.
 */
private class AmbientView(context: Context) : ImageView(context) {
    private val feather = Paint().apply { xfermode = PorterDuffXfermode(PorterDuff.Mode.DST_IN) }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        val fade = 160f * resources.displayMetrics.density
        feather.shader = LinearGradient(
            0f, h - fade, 0f, h.toFloat(), Color.BLACK, Color.TRANSPARENT, Shader.TileMode.CLAMP,
        )
    }

    override fun onDraw(canvas: Canvas) {
        val layer = canvas.saveLayer(0f, 0f, width.toFloat(), height.toFloat(), null)
        super.onDraw(canvas)
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), feather)
        canvas.restoreToCount(layer)
    }
}

/**
 * One slide at full size: the ambient layer (a flipped, heavily blurred,
 * darkened copy of the photo that carries the photo's colour into the bottom
 * of the screen), the faded photo, and the caption.
 *
 * Android 12+ blurs the real photo with a [RenderEffect]; Android 10–11 has
 * no cheap live blur, so it draws a pre-blurred copy shipped as a resource.
 * The darkening and saturation are the same colour matrix on both paths.
 */
class SlideLayer(context: Context, val slide: Slide, position: Int, count: Int) : ViewGroup(context) {
    private val density = resources.displayMetrics.density
    private val ambient = AmbientView(context)
    private val ambientWash = View(context)
    private val photo = FadedPhotoView(context)
    private val caption = TextView(context)

    /** Set by [HomeRoot] before each measure: where the page dots sit. */
    var dotsTop = 0

    init {
        ambient.scaleType = ImageView.ScaleType.CENTER_CROP
        ambient.scaleY = -1f
        ambient.colorFilter = ColorMatrixColorFilter(ColorMatrix().apply {
            val sat = ColorMatrix().apply { setSaturation(1.4f) }
            val dim = ColorMatrix().apply { setScale(.42f, .42f, .42f, 1f) }
            setConcat(dim, sat)
        })
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ambient.setImageResource(slide.photo)
            val sigma = 48f * density
            ambient.setRenderEffect(RenderEffect.createBlurEffect(sigma, sigma, Shader.TileMode.CLAMP))
        } else {
            ambient.setImageResource(slide.blurred)
        }
        ambientWash.background = android.graphics.drawable.GradientDrawable(
            android.graphics.drawable.GradientDrawable.Orientation.BOTTOM_TOP,
            intArrayOf(Color.argb(38, 0, 0, 0), Color.argb(115, 0, 0, 0)),
        )
        photo.setImageResource(slide.photo)
        caption.apply {
            setText(slide.caption)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 30f)
            typeface = android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
            letterSpacing = -.035f
            setLineSpacing(0f, 1.08f)
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER_HORIZONTAL
            setShadowLayer(24f * density, 0f, 2f * density, Color.argb(153, 0, 0, 0))
            importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO
        }
        addView(ambient); addView(ambientWash); addView(photo); addView(caption)
        // One TalkBack stop per slide, describing the photo and what it says.
        contentDescription = context.getString(R.string.home_slide_description, context.getString(slide.caption), position + 1, count)
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_YES
    }

    private fun dp(v: Int) = (v * density).toInt()
    private fun photoHeight() = dotsTop + dp(100)

    override fun onMeasure(wSpec: Int, hSpec: Int) {
        val w = MeasureSpec.getSize(wSpec)
        val h = MeasureSpec.getSize(hSpec)
        setMeasuredDimension(w, h)
        photo.measure(exactly(w), exactly(photoHeight()))
        val ambientTop = photoHeight() - dp(340)
        val aw = w + dp(160)
        val ah = h - ambientTop + dp(80)
        ambient.measure(exactly(aw), exactly(ah))
        ambientWash.measure(exactly(aw), exactly(ah))
        caption.measure(MeasureSpec.makeMeasureSpec(w - dp(56), MeasureSpec.AT_MOST), MeasureSpec.UNSPECIFIED)
    }

    override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
        val ambientTop = photoHeight() - dp(340)
        ambient.layout(-dp(80), ambientTop, measuredWidth + dp(80), ambientTop + ambient.measuredHeight)
        ambientWash.layout(-dp(80), ambientTop, measuredWidth + dp(80), ambientTop + ambient.measuredHeight)
        photo.layout(0, 0, measuredWidth, photo.measuredHeight)
        val bottom = dotsTop - dp(24)
        val cl = (measuredWidth - caption.measuredWidth) / 2
        caption.layout(cl, bottom - caption.measuredHeight, cl + caption.measuredWidth, bottom)
    }

    private fun exactly(px: Int) = MeasureSpec.makeMeasureSpec(px, MeasureSpec.EXACTLY)
}

/** Four little pills: the current one is long and bright, and slides to the next. */
class DotsView(context: Context, private val count: Int) : View(context) {
    private val d = resources.displayMetrics.density
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private var pos = 0f
    private var animator: ValueAnimator? = null

    init { importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO }

    fun select(index: Int, durationMs: Long) {
        animator?.cancel()
        if (durationMs <= 0L) { pos = index.toFloat(); invalidate(); return }
        animator = ValueAnimator.ofFloat(pos, index.toFloat()).apply {
            duration = durationMs
            addUpdateListener { pos = it.animatedValue as Float; invalidate() }
            start()
        }
    }

    private fun widthOf(i: Int) = (6f + 14f * (1f - kotlin.math.abs(pos - i)).coerceIn(0f, 1f)) * d

    override fun onMeasure(w: Int, h: Int) = setMeasuredDimension(
        resolveSize((20 * d + (count - 1) * 13 * d).toInt(), w), (6 * d).toInt(),
    )

    override fun onDraw(canvas: Canvas) {
        val total = (0 until count).sumOf { widthOf(it).toDouble() }.toFloat() + (count - 1) * 7 * d
        var x = (width - total) / 2f
        for (i in 0 until count) {
            val w = widthOf(i)
            val on = (1f - kotlin.math.abs(pos - i)).coerceIn(0f, 1f)
            paint.color = blend(Color.argb(82, 255, 255, 255), Color.rgb(0xF1, 0xEF, 0xE9), on)
            canvas.drawRoundRect(x, 0f, x + w, height.toFloat(), 3 * d, 3 * d, paint)
            x += w + 7 * d
        }
    }

    private fun blend(a: Int, b: Int, t: Float): Int = Color.argb(
        (Color.alpha(a) + (Color.alpha(b) - Color.alpha(a)) * t).toInt(),
        (Color.red(a) + (Color.red(b) - Color.red(a)) * t).toInt(),
        (Color.green(a) + (Color.green(b) - Color.green(a)) * t).toInt(),
        (Color.blue(a) + (Color.blue(b) - Color.blue(a)) * t).toInt(),
    )
}

/**
 * The screen's layout and the carousel's behaviour. The bottom block (mark,
 * line, buttons) is anchored to the bottom; the dots, caption and photo are
 * placed relative to its top, so the picture keeps its proportions whatever
 * the screen's height.
 */
class HomeRoot(
    context: Context,
    private val slides: List<Slide>,
    private val bottom: View,
    private val onSlideChanged: (Int) -> Unit = {},
) : ViewGroup(context) {
    private val d = resources.displayMetrics.density
    private val layers = slides.mapIndexed { i, s -> SlideLayer(context, s, i, slides.size) }
    private val dots = DotsView(context, slides.size)
    private val slop = ViewConfiguration.get(context).scaledTouchSlop
    private var current = 0
    private var downX = 0f
    private var downY = 0f
    private var swiping = false
    private val advance = Runnable { go(CarouselPolicy.next(current, slides.size), CarouselPolicy.AUTO_FADE_MS) }

    var insetBottom = 0
        set(v) { field = v; requestLayout() }

    init {
        setBackgroundColor(Color.parseColor("#050505"))
        layers.forEach { addView(it) }
        addView(dots)
        addView(bottom)
        layers.forEachIndexed { i, l -> l.alpha = if (i == 0) 1f else 0f }
        // TalkBack's scroll gestures move between slides.
        accessibilityDelegate = object : AccessibilityDelegate() {
            override fun onInitializeAccessibilityNodeInfo(host: View, info: AccessibilityNodeInfo) {
                super.onInitializeAccessibilityNodeInfo(host, info)
                info.addAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_SCROLL_FORWARD)
                info.addAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_SCROLL_BACKWARD)
            }

            override fun performAccessibilityAction(host: View, action: Int, args: android.os.Bundle?): Boolean = when (action) {
                AccessibilityNodeInfo.ACTION_SCROLL_FORWARD -> { go(CarouselPolicy.next(current, slides.size), CarouselPolicy.SWIPE_FADE_MS); true }
                AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD -> { go(CarouselPolicy.previous(current, slides.size), CarouselPolicy.SWIPE_FADE_MS); true }
                else -> super.performAccessibilityAction(host, action, args)
            }
        }
    }

    private fun animatorScale() = android.provider.Settings.Global.getFloat(
        context.contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f,
    )

    private fun touchExploration() =
        (context.getSystemService(Context.ACCESSIBILITY_SERVICE) as android.view.accessibility.AccessibilityManager).isTouchExplorationEnabled

    fun start() = schedule()

    fun stop() = removeCallbacks(advance)

    private fun schedule() {
        removeCallbacks(advance)
        if (CarouselPolicy.autoAdvances(animatorScale(), touchExploration())) postDelayed(advance, CarouselPolicy.SLIDE_MS)
    }

    private fun go(index: Int, fadeBaseMs: Long) {
        if (index == current) { schedule(); return }
        val ms = CarouselPolicy.fadeMillis(fadeBaseMs, animatorScale())
        val incoming = layers[index]
        layers.forEach { it.animate().cancel() }
        layers.forEachIndexed { i, l -> if (i != index && i != current) l.alpha = 0f }
        incoming.alpha = 0f
        incoming.bringToFront()
        // Keep the dots and the bottom block above the photos.
        dots.bringToFront(); bottom.bringToFront()
        val outgoing = layers[current]
        current = index
        dots.select(index, ms.coerceAtLeast(0L))
        if (ms == 0L) { incoming.alpha = 1f; outgoing.alpha = 0f }
        else incoming.animate().alpha(1f).setDuration(ms)
            .setInterpolator(android.view.animation.PathInterpolator(.4f, 0f, .2f, 1f))
            .withEndAction { if (outgoing !== layers[current]) outgoing.alpha = 0f }.start()
        CarouselPolicy.lastShown = index
        onSlideChanged(index)
        schedule()
    }

    override fun onInterceptTouchEvent(ev: MotionEvent): Boolean {
        when (ev.actionMasked) {
            MotionEvent.ACTION_DOWN -> { downX = ev.x; downY = ev.y; swiping = false; removeCallbacks(advance) }
            MotionEvent.ACTION_MOVE -> if (!swiping && kotlin.math.abs(ev.x - downX) > slop &&
                kotlin.math.abs(ev.x - downX) > kotlin.math.abs(ev.y - downY)) swiping = true
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> schedule()
        }
        return swiping
    }

    override fun onTouchEvent(ev: MotionEvent): Boolean {
        when (ev.actionMasked) {
            MotionEvent.ACTION_DOWN -> return true
            MotionEvent.ACTION_UP -> {
                val dx = ev.x - downX
                if (CarouselPolicy.isSwipe(dx, ev.y - downY, CarouselPolicy.SWIPE_DP * d)) {
                    go(if (dx < 0) CarouselPolicy.next(current, slides.size) else CarouselPolicy.previous(current, slides.size), CarouselPolicy.SWIPE_FADE_MS)
                } else schedule()
                swiping = false
            }
            MotionEvent.ACTION_CANCEL -> { swiping = false; schedule() }
        }
        return true
    }

    private fun dp(v: Int) = (v * d).toInt()

    override fun onMeasure(wSpec: Int, hSpec: Int) {
        val w = MeasureSpec.getSize(wSpec)
        val h = MeasureSpec.getSize(hSpec)
        setMeasuredDimension(w, h)
        bottom.measure(MeasureSpec.makeMeasureSpec(w, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(h, MeasureSpec.AT_MOST))
        val dotsTop = h - bottom.measuredHeight - dp(92)
        layers.forEach {
            it.dotsTop = dotsTop
            it.measure(MeasureSpec.makeMeasureSpec(w, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(h, MeasureSpec.EXACTLY))
        }
        dots.measure(MeasureSpec.makeMeasureSpec(w, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(dp(6), MeasureSpec.EXACTLY))
    }

    override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
        val w = r - l
        val h = b - t
        layers.forEach { it.layout(0, 0, w, h) }
        val bt = h - bottom.measuredHeight
        bottom.layout(0, bt, w, h)
        val dotsTop = bt - dp(92)
        dots.layout(0, dotsTop, w, dotsTop + dots.measuredHeight)
    }
}
