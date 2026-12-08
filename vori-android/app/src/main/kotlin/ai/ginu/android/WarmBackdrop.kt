package ai.ginu.android

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.Shader
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout

/**
 * The home carousel's look without its content, frozen on the slide home last showed: the photo
 * at the top melting into the flat brand copper below (the launch splash's colour, whatever the slide). About's loading screen sits on it. Same
 * geometry as vori-ios `CarouselView(backdropOnlyStartingAt:)`: the photo is 540/874 of the
 * height, the accent starts at 200/874 and is feathered in over 60dp.
 */
class WarmBackdrop(context: Context, slideIndex: Int = CarouselPolicy.lastShown) : ViewGroup(context) {
    private val slide = homeSlides[slideIndex.coerceIn(0, homeSlides.lastIndex)]
    private val d = resources.displayMetrics.density
    private val accent = Accent(context, context.getColor(R.color.ginu_launch_copper))
    private val photo = FadedPhotoView(context).apply { setImageResource(slide.photo) }

    init {
        addView(accent)
        addView(photo)
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO
    }

    override fun onMeasure(wSpec: Int, hSpec: Int) {
        val w = MeasureSpec.getSize(wSpec)
        val h = MeasureSpec.getSize(hSpec)
        setMeasuredDimension(w, h)
        photo.measure(MeasureSpec.makeMeasureSpec(w, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(h * 540 / 874, MeasureSpec.EXACTLY))
        val top = h * 200 / 874
        accent.measure(MeasureSpec.makeMeasureSpec(w, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(h - top, MeasureSpec.EXACTLY))
    }

    override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
        val h = b - t
        accent.layout(0, h * 200 / 874, r - l, h)
        photo.layout(0, 0, r - l, photo.measuredHeight)
    }

    /** A flat colour whose top 60dp fades in from clear. */
    private class Accent(context: Context, private val color: Int) : View(context) {
        private val paint = Paint()
        override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
            val feather = minOf(1f, 60 * resources.displayMetrics.density / h.coerceAtLeast(1))
            paint.shader = LinearGradient(
                0f, 0f, 0f, h.toFloat(), intArrayOf(color and 0xFFFFFF, color, color),
                floatArrayOf(0f, feather, 1f), Shader.TileMode.CLAMP,
            )
        }
        override fun onDraw(canvas: Canvas) = canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), paint)
    }
}

/**
 * The three copper washes of the "Linework warm" ground (pairing's backdrop), from
 * vori-ios `CopperGroundView`: top-left, a bottom wash at 58%/80%, and a wide one from the
 * bottom-right corner. Each is an ellipse sized as a fraction of the screen.
 */
class CopperGroundView(context: Context) : View(context) {
    private class Wash(
        val rx: Float, val ry: Float, val cx: Float, val cy: Float,
        val core: Int, val inner: Int, val mid: Float, val end: Float,
    )

    private fun c(r: Int, g: Int, b: Int, a: Float) = Color.argb((a * 255).toInt(), r, g, b)

    private val washes = listOf(
        Wash(.70f, .26f, 0f, 0f, c(214, 132, 62, .24f), c(232, 106, 43, .07f), .45f, .80f),
        Wash(.95f, .34f, .58f, .80f, c(214, 132, 62, .30f), c(232, 106, 43, .10f), .45f, .78f),
        Wash(1.30f, .60f, 1f, 1f, c(205, 128, 56, .30f), c(232, 106, 43, .10f), .42f, .76f),
    )
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)

    init {
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO
        setBackgroundColor(resources.getColor(R.color.ginu_glow_edge, null))
    }

    override fun onDraw(canvas: Canvas) {
        for (w in washes) {
            // A unit circle stretched into the ellipse.
            val gradient = RadialGradient(
                0f, 0f, 1f, intArrayOf(w.core, w.inner, w.inner and 0xFFFFFF),
                floatArrayOf(0f, w.mid, w.end), Shader.TileMode.CLAMP,
            )
            paint.shader = gradient
            canvas.save()
            canvas.translate(w.cx * width, w.cy * height)
            canvas.scale(w.rx * width, w.ry * height)
            canvas.drawCircle(0f, 0f, 1f, paint)
            canvas.restore()
        }
    }
}
